"""Monitor tracked Substack newsletters for new posts."""

import logging
import sys
from pathlib import Path
from time import sleep
from typing import Any, Dict, List

import requests

from retrieve_bot.config import is_post_seen

SUBSTACK_API_DIR = str(Path(__file__).parent.parent / "substack_api")
if SUBSTACK_API_DIR not in sys.path:
    sys.path.insert(0, SUBSTACK_API_DIR)

logger = logging.getLogger(__name__)

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/91.0.4472.77 Safari/537.36"
    )
}


def normalize_substack_url(username_or_url: str) -> str:
    """Accept 'username', 'username.substack.com', or full URL."""
    s = username_or_url.strip().rstrip("/")
    if s.startswith("http"):
        return s
    if ".substack.com" in s:
        return f"https://{s}"
    return f"https://{s}.substack.com"


def _resolve_publication_url(profile_url: str) -> str:
    """Given a substack.com/@user profile URL, find the actual publication URL
    by querying the Substack public_profile API."""
    import re as _re
    handle_match = _re.search(r'substack\.com/@([^/?#]+)', profile_url)
    if not handle_match:
        return ""
    handle = handle_match.group(1)

    api_url = f"https://substack.com/api/v1/user/{handle}/public_profile"
    try:
        resp = requests.get(api_url, headers=HEADERS, timeout=30)
        resp.raise_for_status()
        data = resp.json()
    except Exception:
        return ""

    pub_users = data.get("publicationUsers", [])
    primary = next((pu for pu in pub_users if pu.get("is_primary")), None)
    if not primary:
        primary = pub_users[0] if pub_users else None
    if not primary:
        return ""

    pub = primary.get("publication", {})
    custom_domain = pub.get("custom_domain", "")
    subdomain = pub.get("subdomain", "")

    if custom_domain:
        return f"https://{custom_domain}".rstrip("/")
    if subdomain:
        return f"https://{subdomain}.substack.com"
    return ""


def fetch_recent_posts_raw(newsletter_url: str, limit: int = 15) -> list:
    """Hit the archive endpoint directly – one request per newsletter."""
    # Substack rejects offset=0 with HTTP 400, so leave offset out entirely.
    endpoint = f"{newsletter_url}/api/v1/archive?sort=new&limit={limit}"
    resp = requests.get(endpoint, headers=HEADERS, timeout=30)
    sleep(2)
    resp.raise_for_status()

    if "/api/v1/archive" not in resp.url:
        pub_url = _resolve_publication_url(resp.url)
        if not pub_url:
            raise RuntimeError(f"Could not find publication URL from {resp.url}")
        retry_url = f"{pub_url}/api/v1/archive?sort=new&limit={limit}"
        resp = requests.get(retry_url, headers=HEADERS, timeout=30)
        sleep(2)
        resp.raise_for_status()

    # Substack now wraps the list as {"posts": [...]}; it used to be a bare list.
    data = resp.json()
    posts = data.get("posts") if isinstance(data, dict) else data
    if not isinstance(posts, list):
        raise RuntimeError(f"Unexpected archive response from {resp.url}")
    return posts


def check_substack_for_new_posts(usernames: List[str]) -> List[Dict[str, Any]]:
    """Return metadata dicts for all unseen posts across tracked newsletters."""
    new_posts: List[Dict[str, Any]] = []

    for username in usernames:
        try:
            url = normalize_substack_url(username)
            raw_posts = fetch_recent_posts_raw(url, limit=15)

            for post_data in raw_posts:
                post_id_val = post_data.get("id", post_data.get("slug", ""))
                post_id = f"substack_{post_id_val}"

                if is_post_seen(post_id):
                    continue

                canonical_url = post_data.get("canonical_url", "")
                if not canonical_url:
                    slug = post_data.get("slug", "")
                    canonical_url = f"{url}/p/{slug}" if slug else url

                new_posts.append(
                    {
                        "id": post_id,
                        "platform": "substack",
                        "source": username,
                        "title": post_data.get("title", "Untitled"),
                        "subtitle": post_data.get("subtitle", ""),
                        "url": canonical_url,
                        "date": post_data.get("post_date", ""),
                    }
                )

        except Exception as exc:
            logger.warning("Substack check failed for %s: %s", username, exc)

    return new_posts


def get_post_html_content(post_url: str) -> str:
    """Fetch the full HTML body of a single Substack post."""
    try:
        from substack_api import Post

        post = Post(post_url)
        return post.get_content() or ""
    except Exception as exc:
        logger.warning("Content fetch failed for %s: %s", post_url, exc)
        return ""
