from __future__ import annotations

import asyncio
import html
import json
import re
from math import ceil
from pathlib import Path
from typing import Any, Mapping
from urllib.parse import parse_qsl, quote, urlencode, urlparse, urlunparse
from urllib.request import Request, urlopen

from cli_downloader.core.browser_auth import browser_session_cookies, cookie_header_for_url
from cli_downloader.core.models import (
    Asset,
    AssetKind,
    AssetList,
    DownloadStrategy,
    DownloadStrategyPlan,
    ResolveRequest,
    ResolvedItem,
)
from cli_downloader.core.operations import (
    AssetData,
    GalleryData,
    ListItemData,
    ListPageData,
    OperationRequest,
    OperationResult,
    PageInfo,
    ResultKind,
    RouteMatch,
)
from cli_downloader.sites.manifest import SiteManifest, site_manifest_from_json_file
from cli_downloader.core.widgets import (
    Action,
    ActionKind,
    Button,
    ListItem,
    ListView,
    Page,
    Pagination,
    SelectionMode,
    Text,
    Title,
)


_X_ROOT = "https://x.com"
_X_API_BASE = "https://x.com/i/api/graphql"
_X_GUEST_ACTIVATE = "https://api.x.com/1.1/guest/activate.json"
_X_GUEST_BEARER = (
    "Bearer AAAAAAAAAAAAAAAAAAAAANRILgAAAAAAnNwIzUejRCOuH5E6I8xnZz4puTs"
    "%3D1Zv7ttfk8LF81IUq16cHjhLTvJu4FA33AGWWjCpTnA"
)

# Default feature switches sent with every GraphQL timeline request.
_FEATURE_SWITCHES = json.dumps(
    {
        "rweb_video_screen_enabled": False,
        "rweb_cashtags_enabled": False,
        "profile_label_improvements_pcf_label_in_post_enabled": True,
        "responsive_web_profile_redirect_enabled": True,
        "rweb_tipjar_consumption_enabled": True,
        "verified_phone_label_enabled": False,
        "creator_subscriptions_tweet_preview_api_enabled": True,
        "responsive_web_graphql_timeline_navigation_enabled": True,
        "responsive_web_graphql_skip_user_profile_image_extensions_enabled": False,
        "premium_content_api_read_enabled": False,
        "communities_web_enable_tweet_community_results_fetch": True,
        "c9s_tweet_anatomy_moderator_badge_enabled": True,
        "responsive_web_grok_analyze_button_fetch_trends_enabled": False,
        "responsive_web_grok_analyze_post_followups_enabled": True,
        "responsive_web_grok_share_attachment_enabled": True,
        "articles_preview_enabled": True,
        "responsive_web_edit_tweet_api_enabled": True,
        "graphql_is_translatable_rweb_tweet_is_translatable_enabled": True,
        "view_counts_everywhere_api_enabled": True,
        "longform_notetweets_consumption_enabled": True,
        "responsive_web_twitter_article_tweet_consumption_enabled": True,
        "tweet_awards_web_tipping_enabled": False,
        "responsive_web_grok_show_grok_translated_post": False,
        "responsive_web_grok_analysis_button_from_backend": True,
        "creator_subscriptions_quote_tweet_preview_enabled": False,
        "longform_notetweets_rich_text_read_enabled": True,
        "longform_notetweets_inline_media_enabled": True,
        "rweb_video_timestamps_enabled": True,
        "responsive_web_grok_image_annotation_enabled": True,
        "responsive_web_grok_imagine_annotation_enabled": True,
        "responsive_web_grok_community_note_auto_translation_is_enabled": True,
        "responsive_web_enhance_cards_enabled": False,
    },
    separators=(",", ":"),
)

_META_TAG = re.compile(r"<meta\s+[^>]*>", re.IGNORECASE)
_META_ATTRIBUTE = re.compile(r"([A-Za-z_:][\w:.-]*)=[\"']([^\"']*)[\"']")
_JSON_SCRIPT = re.compile(
    r"<script[^>]*type=[\"']application/json[\"'][^>]*>(?P<body>.*?)</script>",
    re.IGNORECASE | re.DOTALL,
)
_JS_SCRIPT_SRC = re.compile(
    r'<script[^>]*src=["\']([^"\']*main[^"\']*\.js)["\']', re.IGNORECASE
)
_QUERY_ID = re.compile(
    r'queryId\s*:\s*"([^"]+)"\s*,\s*operationName\s*:\s*"(UserTweets|UserByScreenName|TweetResultByRestId)"|'
    r'operationName\s*:\s*"(UserTweets|UserByScreenName|TweetResultByRestId)"\s*,\s*queryId\s*:\s*"([^"]+)"'
)
_REQUIRED_API_OPERATIONS = ("UserTweets", "UserByScreenName", "TweetResultByRestId")


class Plugin:
    site_id = "x"
    display_name = "X"

    def __init__(self) -> None:
        self._manifest = site_manifest_from_json_file(
            Path(__file__).parent / "manifests" / "site.json"
        )
        self._user_agent = "Mozilla/5.0 CLI-Downloader/0.1"
        self._timeout = 30.0
        self._browser_session: str | None = None
        self._query_ids: dict[str, str] = {}
        self._guest_token: str | None = None

    def get_manifest_name(self) -> str:
        return "site.json"

    def get_manifest(self) -> SiteManifest:
        return self._manifest

    def configure(self, settings: Mapping[str, object], secrets: Mapping[str, object]) -> None:
        self._user_agent = str(settings.get("http.user_agent", self._user_agent))
        self._timeout = float(settings.get("http.timeout_seconds", 30.0))
        session = secrets.get("auth.session")
        self._browser_session = str(session) if session else None
        media_qid = str(settings.get("api.user_media_query_id", ""))
        tweets_qid = str(settings.get("api.user_tweets_query_id", ""))
        if media_qid:
            self._query_ids["UserTweets"] = media_qid  # legacy setting name
        if tweets_qid:
            self._query_ids["UserTweets"] = tweets_qid

    def validate_auth_session(self, session: str) -> bool:
        try:
            cookies = browser_session_cookies(session)
        except ValueError:
            return False
        active = {str(cookie["name"]): str(cookie["value"]) for cookie in cookies}
        return bool(active.get("auth_token") and active.get("ct0"))

    def can_handle_url(self, url: str) -> bool:
        return self._manifest.route_url(url) is not None

    def classify_url(self, url: str) -> RouteMatch | None:
        route = self._manifest.route_url(url)
        if route is None or route.operation_schema is None:
            return None
        return RouteMatch(
            plugin_id="x",
            site_id=self.site_id,
            rule_name=route.rule_name,
            operation_id=route.operation,
            normalized_url=url,
            captures=route.captures,
            parameter_schema={
                name: schema.to_dict() for name, schema in route.operation_schema.params.items()
            },
            required_confirmations=("live_network",),
        )

    async def execute(self, request: OperationRequest) -> OperationResult:
        if request.operation_id == "post":
            post = await self._load_post(request.source_url, request.route.captures["post_id"])
            assets = _assets(post)
            return OperationResult(
                request_id=request.request_id,
                result_kind=ResultKind.GALLERY,
                data=GalleryData(
                    source_url=request.source_url,
                    site_id=self.site_id,
                    gallery_id=_post_id(post),
                    title=_title(post),
                    authors=(_author_name(post),),
                    expected_asset_count=len(assets.assets),
                    metadata={"username": _username(post)},
                ),
            )
        if request.operation_id == "user_media":
            return await self._user_timeline_result(request, media_only=True)
        if request.operation_id == "user_tweets":
            return await self._user_timeline_result(request, media_only=False)
        raise ValueError(f"unsupported X operation: {request.operation_id}")

    async def resolve(self, request: ResolveRequest) -> ResolvedItem:
        route = self.classify_url(request.url)
        if route is None or route.operation_id != "post":
            raise ValueError("X download items must be post URLs")
        url_username = route.captures.get("username", "")
        post = await self._load_post(request.url, route.captures["post_id"])
        return ResolvedItem(
            site_id=self.site_id,
            source_url=request.url,
            title=_title(post),
            metadata={
                "gallery_id": _post_id(post),
                "post_id": _post_id(post),
                "author_name": _author_name(post, fallback=url_username),
                "username": _username(post) or url_username,
                "post": post,
            },
        )

    async def list_assets(self, item: ResolvedItem) -> AssetList:
        post = item.metadata.get("post")
        if not isinstance(post, Mapping):
            post = await self._load_post(item.source_url, str(item.metadata["post_id"]))
        return _assets(post)

    async def choose_strategy(self, item: ResolvedItem) -> DownloadStrategyPlan:
        return DownloadStrategyPlan(
            strategy=DownloadStrategy.DIRECT,
            reason="x_original_media",
            assets=await self.list_assets(item),
        )

    async def fetch(self, asset: Asset) -> bytes:
        referer = str(asset.metadata.get("referer") or f"{_X_ROOT}/")

        def request_bytes() -> bytes:
            headers = {
                "User-Agent": self._user_agent,
                "Referer": referer,
                "Accept": "*/*",
                "Accept-Language": "en-US,en;q=0.9",
            }
            if self._browser_session:
                cookie = cookie_header_for_url(self._browser_session, asset.url)
                if cookie:
                    headers["Cookie"] = cookie
            req = Request(asset.url, headers=headers)
            with urlopen(req, timeout=self._timeout) as response:
                return response.read()

        return await asyncio.to_thread(request_bytes)

    # ------------------------------------------------------------------
    # Timeline batch operations (shared by user_media and user_tweets)
    # ------------------------------------------------------------------

    async def _user_timeline_result(
        self, request: OperationRequest, *, media_only: bool
    ) -> OperationResult:
        username = request.route.captures["username"]
        page = int(request.params.get("page", 1))
        page_size = int(request.params.get("page_size", 20))

        document = await self._get_text(request.source_url)

        # 1) Try HTML-embedded data (JSON scripts + __INITIAL_STATE__)
        posts, _cursor = _parse_document(document)
        posts = [p for p in posts if not _is_retweet(p)]
        if media_only:
            posts = [p for p in posts if _media(p)]

        # 2) Fall back to GraphQL API
        total_items = 0
        total_pages = 1
        if not posts:
            await self._activate_guest_token()
            await self._ensure_query_ids_and_token(document)

            # Get REST ID and total counts from user profile
            profile = await self._get_user_profile(username, document)
            if profile:
                rest_id = str(profile["rest_id"])
                profile_total = profile["media_count"] if media_only else profile["statuses_count"]
                total_items = profile_total
                total_pages = max(1, ceil(total_items / page_size))

                # Clamp page to valid range
                if page > total_pages:
                    page = total_pages

                # Fetch enough API tweets to cover this page (follow cursors)
                needed = page * page_size
                posts = await self._fetch_tweets_for_page(
                    rest_id, needed=needed, media_only=media_only
                )

                # Use min of profile vs actual fetched (API may not return all)
                actual_total = len(posts)
                if total_items and actual_total < total_items:
                    total_items = actual_total
                    total_pages = max(1, ceil(total_items / page_size))
                if not total_items:
                    total_items = actual_total
                    total_pages = max(1, ceil(total_items / page_size))

        # Ensure totals are computed even when HTML parsing succeeded
        if not total_items:
            total_items = len(posts)
            total_pages = max(1, ceil(total_items / page_size))

        # Clamp page to valid range
        if page > total_pages:
            page = total_pages
        start = (page - 1) * page_size
        if page > 1 and not posts:
            page = max(1, ceil(total_items / page_size)) if total_items else 1
            start = (page - 1) * page_size
        selected = posts[start : start + page_size]

        title = f"@{username}" + (" Media" if media_only else "")
        items = tuple(
            ListItemData(
                item_id=_post_id(post),
                source_url=f"{_X_ROOT}/{_username(post) or username}/status/{_post_id(post)}",
                title=_title(post),
                thumbnail=_thumbnail(post),
                summary=_text(post) or None,
                resolved=False,
                metadata={"media_count": len(_media(post)), "username": _username(post)},
            )
            for post in selected
        )

        # Pagination with accurate totals from profile
        op_id = request.operation_id
        previous_action = None
        if page > 1:
            previous_action = Action(
                action_id="previous_page",
                kind=ActionKind.INVOKE_OPERATION,
                operation_id=op_id,
                params={"page": page - 1, "page_size": page_size},
            )
        next_action = None
        if page < total_pages:
            next_action = Action(
                action_id="next_page",
                kind=ActionKind.INVOKE_OPERATION,
                operation_id=op_id,
                params={"page": page + 1, "page_size": page_size},
            )

        available_actions = tuple(
            a.action_id for a in (previous_action, next_action) if a is not None
        ) + ("download_selected",)

        post_count_text = f"{total_items} posts" if total_items else "posts"

        return OperationResult(
            request_id=request.request_id,
            result_kind=ResultKind.LIST_PAGE,
            data=ListPageData(
                title=title,
                items=items,
                page_info=PageInfo(
                    current_page=page,
                    page_size=page_size,
                    total_items=total_items or None,
                    total_pages=total_pages,
                ),
            ),
            page=Page(
                header=(
                    Title(text=title),
                    Text(text=post_count_text),
                ),
                content=(
                    ListView(
                        widget_id="results",
                        items=tuple(
                            ListItem(
                                widget_id=item.item_id,
                                title=item.title,
                                text=item.summary,
                            )
                            for item in items
                        ),
                        selection_mode=SelectionMode.MULTIPLE,
                    ),
                    Pagination(
                        widget_id="pagination",
                        current_page=page,
                        total_pages=total_pages,
                        previous_action=previous_action,
                        next_action=next_action,
                    ),
                ),
                actions=(
                    Button(
                        widget_id="download_selected",
                        text="Download selected",
                        action=Action(
                            action_id="download_selected",
                            kind=ActionKind.DOWNLOAD,
                        ),
                    ),
                ),
            ),
            available_actions=available_actions,
        )

    async def _fetch_tweets_for_page(
        self, rest_id: str, *, needed: int, media_only: bool
    ) -> list[dict[str, Any]]:
        """Fetch enough tweets from the API to cover the requested page."""
        posts: list[dict[str, Any]] = []
        seen: set[str] = set()
        cursor: str | None = None
        while len(posts) < needed:
            batch, cursor = await self._fetch_timeline_api(
                rest_id_or_username=rest_id,
                count=200,
                cursor=cursor,
            )
            if not batch:
                break
            if media_only:
                batch = [p for p in batch if _media(p)]
            for p in batch:
                pid = _post_id(p)
                if pid not in seen:
                    seen.add(pid)
                    posts.append(p)
            if not cursor:
                break
        return posts

    # ------------------------------------------------------------------
    # Guest token
    # ------------------------------------------------------------------

    async def _activate_guest_token(self) -> str | None:
        """Obtain a guest token for unauthenticated GraphQL API access."""
        if self._guest_token:
            return self._guest_token

        def request_token() -> str | None:
            headers = {
                "User-Agent": self._user_agent,
                "Authorization": _X_GUEST_BEARER,
            }
            req = Request(_X_GUEST_ACTIVATE, headers=headers, method="POST")
            try:
                with urlopen(req, timeout=self._timeout) as response:
                    data = json.loads(response.read().decode("utf-8", errors="replace"))
                    return str(data.get("guest_token", "") or "")
            except Exception:
                return None

        token = await asyncio.to_thread(request_token)
        if token:
            self._guest_token = token
        return self._guest_token

    # ------------------------------------------------------------------
    # User profile (REST ID + counts via HTML or UserByScreenName API)
    # ------------------------------------------------------------------

    async def _get_user_profile(
        self, username: str, page_html: str
    ) -> dict[str, int] | None:
        """Resolve a screen name to rest_id, media_count, statuses_count."""
        # 1) Try embedded data in HTML
        roots = _parse_json_blobs(page_html)
        for root in roots:
            rest = _find_rest_id_in_data(root, username)
            if rest:
                return {"rest_id": int(rest), "media_count": 0, "statuses_count": 0}

        # 2) Use UserByScreenName GraphQL API
        qid = self._query_ids.get("UserByScreenName")
        if not qid:
            return None

        variables = json.dumps(
            {"screen_name": username, "withSafetyModeUserFields": True},
            separators=(",", ":"),
        )
        params = {
            "variables": variables,
            "features": json.dumps(
                {"hidden_profile_subscriptions_enabled": True}, separators=(",", ":")
            ),
        }
        url = f"{_X_API_BASE}/{qid}/UserByScreenName?{urlencode(params, quote_via=quote)}"

        try:
            data = await self._get_json(url)
        except Exception:
            return None

        user = data.get("data", {}).get("user", {})
        if not isinstance(user, Mapping):
            return None
        result = user.get("result", user)
        if not isinstance(result, Mapping):
            return None
        rest_id = result.get("rest_id") or (
            (result.get("legacy") or {}).get("id_str") if isinstance(result.get("legacy"), Mapping) else None
        )
        if not rest_id:
            return None
        legacy = result.get("legacy", {})
        return {
            "rest_id": int(rest_id),
            "media_count": int(legacy.get("media_count", 0)) if isinstance(legacy, Mapping) else 0,
            "statuses_count": int(legacy.get("statuses_count", 0)) if isinstance(legacy, Mapping) else 0,
        }

    async def _get_rest_id(self, username: str, page_html: str) -> str | None:
        """Resolve a screen name to a numeric REST ID (backward compat wrapper)."""
        profile = await self._get_user_profile(username, page_html)
        return str(profile["rest_id"]) if profile else None

    # ------------------------------------------------------------------
    # Query ID auto-discovery from JS bundle
    # ------------------------------------------------------------------

    async def _ensure_query_ids_and_token(self, page_html: str) -> None:
        """Discover missing query IDs from the page's main JS bundle."""
        missing = [
            name for name in _REQUIRED_API_OPERATIONS if name not in self._query_ids
        ]
        if not missing:
            return

        js_match = _JS_SCRIPT_SRC.search(page_html)
        if not js_match:
            return

        js_url = js_match.group(1)
        if not js_url.startswith("http"):
            js_url = f"{_X_ROOT}{js_url}" if js_url.startswith("/") else f"{_X_ROOT}/{js_url}"

        try:
            js_text = await self._get_text(js_url)
        except Exception:
            return

        for m in _QUERY_ID.finditer(js_text):
            name = m.group(2) or m.group(4)
            qid = m.group(1) or m.group(3)
            if name and qid and name not in self._query_ids:
                self._query_ids[name] = qid

    # ------------------------------------------------------------------
    # GraphQL timeline API (uses UserTweets for both media and general)
    # ------------------------------------------------------------------

    async def _fetch_timeline_api(
        self,
        *,
        rest_id_or_username: str | None = None,
        username: str = "",
        document: str = "",
        count: int = 20,
        cursor: str | None = None,
    ) -> tuple[list[dict[str, Any]], str | None]:
        """Call UserTweets GraphQL endpoint and return (posts, next_cursor)."""
        query_id = self._query_ids.get("UserTweets")
        if not query_id:
            return [], None

        # Resolve REST ID if needed
        rest_id = rest_id_or_username
        if not rest_id:
            rest_id = await self._get_rest_id(username, document)
            if not rest_id:
                return [], None

        variables = json.dumps(
            {
                "userId": rest_id,
                "count": count,
                "includePromotedContent": False,
                "withClientEventToken": False,
                "withBirdwatchNotes": False,
                "withVoice": True,
                **({"cursor": cursor} if cursor else {}),
            },
            separators=(",", ":"),
        )

        params = {
            "variables": variables,
            "features": _FEATURE_SWITCHES,
        }
        url = f"{_X_API_BASE}/{query_id}/UserTweets?{urlencode(params, quote_via=quote)}"

        try:
            data = await self._get_json(url)
        except Exception:
            return [], None

        posts: list[dict[str, Any]] = []
        seen: set[str] = set()
        next_cursor: str | None = None

        instructions = _navigate_timeline_instructions(data)
        for instruction in instructions:
            if not isinstance(instruction, Mapping):
                continue
            if instruction.get("type") == "TimelinePinEntry":
                entry = instruction.get("entry")
                if isinstance(entry, Mapping):
                    p = _extract_post_from_entry(entry)
                    if p and not _is_retweet(p):
                        pid = _post_id(p)
                        if pid not in seen:
                            seen.add(pid)
                            posts.append(p)
                continue
            for entry in instruction.get("entries", []) or []:
                if not isinstance(entry, Mapping):
                    continue
                content = entry.get("content")
                if not isinstance(content, Mapping):
                    continue
                if content.get("entryType") == "TimelineTimelineCursor":
                    if content.get("cursorType") == "Bottom":
                        next_cursor = str(content.get("value") or "")
                    continue
                p = _extract_post_from_entry(entry)
                if p and not _is_retweet(p):
                    pid = _post_id(p)
                    if pid not in seen:
                        seen.add(pid)
                        posts.append(p)

        return posts, next_cursor

    async def _get_json(self, url: str) -> dict[str, Any]:
        def request_json() -> dict[str, Any]:
            headers: dict[str, str] = {
                "User-Agent": self._user_agent,
                "Accept": "application/json, text/plain, */*",
                "Authorization": _X_GUEST_BEARER,
                "x-twitter-active-user": "yes",
                "x-twitter-client-language": "en",
                "Referer": "https://x.com/",
                "Origin": "https://x.com",
            }
            if self._guest_token:
                headers["x-guest-token"] = self._guest_token
            if self._browser_session:
                cookie = cookie_header_for_url(self._browser_session, url)
                if cookie:
                    headers["Cookie"] = cookie
                try:
                    cookies = browser_session_cookies(self._browser_session)
                    for c in cookies:
                        if c.get("name") == "ct0":
                            headers["X-Csrf-Token"] = str(c["value"])
                            break
                except Exception:
                    pass
            req = Request(url, headers=headers)
            with urlopen(req, timeout=self._timeout) as response:
                result = json.loads(response.read().decode("utf-8", errors="replace"))
            return result if isinstance(result, Mapping) else {}

        return await asyncio.to_thread(request_json)

    # ------------------------------------------------------------------
    # Legacy HTML loading (post details + SSR pages)
    # ------------------------------------------------------------------

    async def _load_post(self, url: str, post_id: str) -> Mapping[str, Any]:
        # 1) Try HTML-embedded data
        document = await self._get_text(url)
        posts, _ = _parse_document(document)
        for post in posts:
            if _post_id(post) == post_id:
                return post

        # 2) Try Open Graph meta tags
        metadata_post = _parse_meta_post(document, post_id)
        if metadata_post is not None:
            return metadata_post

        # 3) Fall back to TweetResultByRestId GraphQL API
        await self._activate_guest_token()
        await self._ensure_query_ids_and_token(document)
        api_post = await self._load_post_api(post_id, document)
        if api_post is not None:
            return api_post

        raise ValueError(f"X post {post_id} was not present in the page response")

    async def _load_post_api(
        self, post_id: str, page_html: str = ""
    ) -> Mapping[str, Any] | None:
        """Fetch a single post via the TweetResultByRestId GraphQL API."""
        query_id = self._query_ids.get("TweetResultByRestId")
        if not query_id:
            return None

        variables = json.dumps(
            {
                "tweetId": post_id,
                "includePromotedContent": False,
                "withVoice": True,
                "withCommunity": False,
                "withQuickPromoteEligibilityTweetFields": False,
            },
            separators=(",", ":"),
        )
        params = {
            "variables": variables,
            "features": _FEATURE_SWITCHES,
        }
        url = f"{_X_API_BASE}/{query_id}/TweetResultByRestId?{urlencode(params, quote_via=quote)}"

        try:
            data = await self._get_json(url)
        except Exception:
            return None

        result = data.get("data", {}).get("tweetResult", {}).get("result", {})
        if isinstance(result, Mapping):
            if result.get("__typename") == "TweetWithVisibilityResults":
                result = result.get("tweet", result)
            if isinstance(result, Mapping) and (
                _post_id(result) == post_id or _legacy(result).get("id_str") == post_id
            ):
                return dict(result)
        return None

    async def _get_text(self, url: str) -> str:
        def request_text() -> str:
            headers = {
                "User-Agent": self._user_agent,
                "Accept": "text/html,application/xhtml+xml,application/json",
                "Accept-Language": "en-US,en;q=0.9",
            }
            if self._browser_session:
                cookie = cookie_header_for_url(self._browser_session, url)
                if cookie:
                    headers["Cookie"] = cookie
            request = Request(url, headers=headers)
            with urlopen(request, timeout=self._timeout) as response:
                return response.read().decode("utf-8", errors="replace")

        return await asyncio.to_thread(request_text)


# ======================================================================
# HTML / JSON parsing helpers (module level)
# ======================================================================


def _extract_initial_state(document: str) -> Any | None:
    """Extract window.__INITIAL_STATE__ from HTML using brace counting."""
    prefix = "window.__INITIAL_STATE__ = "
    idx = document.find(prefix)
    if idx == -1:
        return None
    start = idx + len(prefix)
    if start >= len(document) or document[start] != "{":
        return None
    depth = 0
    in_string = False
    escape = False
    for i in range(start, len(document)):
        ch = document[i]
        if escape:
            escape = False
            continue
        if ch == "\\" and in_string:
            escape = True
            continue
        if ch == '"':
            in_string = not in_string
            continue
        if in_string:
            continue
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                try:
                    return json.loads(document[start : i + 1])
                except json.JSONDecodeError:
                    return None
    return None


def _parse_json_blobs(document: str) -> list[Any]:
    """Extract root JSON values from raw text, <script> tags, and __INITIAL_STATE__."""
    roots: list[Any] = []

    stripped = document.lstrip()
    if stripped.startswith(("{", "[")):
        try:
            roots.append(json.loads(document))
        except json.JSONDecodeError:
            pass

    for match in _JSON_SCRIPT.finditer(document):
        try:
            roots.append(json.loads(html.unescape(match.group("body"))))
        except json.JSONDecodeError:
            continue

    init = _extract_initial_state(document)
    if init is not None:
        roots.append(init)

    return roots


def _parse_document(document: str) -> tuple[list[Mapping[str, Any]], str | None]:
    roots = _parse_json_blobs(document)
    posts: dict[str, Mapping[str, Any]] = {}
    cursor: str | None = None
    for root in roots:
        for value in _walk(root):
            if not isinstance(value, Mapping):
                continue
            post = _unwrap_post(value)
            if post is not None and _post_id(post) and _media(post):
                posts.setdefault(_post_id(post), post)
            if cursor is None and value.get("cursorType") == "Bottom":
                raw_cursor = value.get("value")
                cursor = str(raw_cursor) if raw_cursor else None
    return list(posts.values()), cursor


def _find_rest_id_in_data(data: Any, username: str) -> str | None:
    """Walk a data structure looking for a user object matching the given username."""
    for value in _walk(data):
        if not isinstance(value, Mapping):
            continue
        # Direct legacy user object
        if (
            value.get("screen_name") == username
            and (value.get("rest_id") or value.get("id_str"))
        ):
            return str(value.get("rest_id") or value.get("id_str"))
        # New API format: core.screen_name at result level
        core = value.get("core")
        if (
            isinstance(core, Mapping)
            and core.get("screen_name") == username
            and (value.get("rest_id") or core.get("id_str"))
        ):
            return str(value.get("rest_id") or core.get("id_str"))
        # Legacy: user_results.result.legacy.screen_name
        ur = value.get("user_results")
        if isinstance(ur, Mapping):
            inner = ur.get("result")
            if isinstance(inner, Mapping):
                legacy = inner.get("legacy")
                if (
                    isinstance(legacy, Mapping)
                    and legacy.get("screen_name") == username
                    and (inner.get("rest_id") or legacy.get("id_str"))
                ):
                    return str(inner.get("rest_id") or legacy.get("id_str"))
    return None


def _navigate_timeline_instructions(data: dict[str, Any]) -> list[Any]:
    """Extract instructions list from a timeline GraphQL response."""
    user = data.get("data", {}).get("user", {})
    if isinstance(user, Mapping):
        user = user.get("result", user)
    if not isinstance(user, Mapping):
        return []

    for timeline_key in ("timeline_v2", "timeline"):
        timeline_container = user.get(timeline_key)
        if isinstance(timeline_container, Mapping):
            timeline = timeline_container.get("timeline")
            if isinstance(timeline, Mapping):
                instructions = timeline.get("instructions")
                if isinstance(instructions, list):
                    return instructions
    return []


def _extract_post_from_entry(entry: Mapping[str, Any]) -> dict[str, Any] | None:
    """Extract a post dict from a timeline API entry."""
    content = entry.get("content")
    if not isinstance(content, Mapping):
        return None
    item_content = content.get("itemContent")
    if not isinstance(item_content, Mapping):
        return None
    tweet_results = item_content.get("tweet_results")
    if not isinstance(tweet_results, Mapping):
        return None
    result = tweet_results.get("result")
    if not isinstance(result, Mapping):
        return None
    if result.get("__typename") == "TweetWithVisibilityResults":
        result = result.get("tweet", result)
    if isinstance(result, Mapping):
        return dict(result)
    return None


def _parse_meta_post(document: str, post_id: str) -> Mapping[str, Any] | None:
    metadata: dict[str, list[str]] = {}
    for tag in _META_TAG.findall(document):
        attributes = {
            key.lower(): html.unescape(value)
            for key, value in _META_ATTRIBUTE.findall(tag)
        }
        key = attributes.get("property") or attributes.get("name")
        content = attributes.get("content")
        if key and content:
            metadata.setdefault(key.lower(), []).append(content)
    description = next(iter(metadata.get("og:description", [])), "")
    creator = next(iter(metadata.get("twitter:creator", [])), "").lstrip("@")
    title = next(iter(metadata.get("og:title", [])), creator or post_id)
    images = []
    seen: set[str] = set()
    for value in metadata.get("og:image", []) + metadata.get("twitter:image", []):
        normalized = value.removesuffix(":large")
        if "/media/" in normalized and normalized not in seen:
            seen.add(normalized)
            images.append({
                "id_str": normalized.rsplit("/", 1)[-1],
                "type": "photo",
                "media_url_https": normalized,
            })
    if not images:
        return None
    author_name = title.split(" (@", 1)[0] if " (@" in title else creator
    return {
        "rest_id": post_id,
        "core": {"user_results": {"result": {"legacy": {
            "name": author_name, "screen_name": creator,
        }}}},
        "legacy": {
            "id_str": post_id,
            "full_text": description,
            "extended_entities": {"media": images},
        },
    }


def _walk(value: Any):
    yield value
    if isinstance(value, Mapping):
        for child in value.values():
            yield from _walk(child)
    elif isinstance(value, list):
        for child in value:
            yield from _walk(child)


def _unwrap_post(value: Mapping[str, Any]) -> Mapping[str, Any] | None:
    candidate: Any = value
    for key in ("tweet", "tweet_results", "result"):
        if isinstance(candidate, Mapping) and isinstance(candidate.get(key), Mapping):
            candidate = candidate[key]
    if isinstance(candidate, Mapping) and candidate.get("__typename") == "TweetWithVisibilityResults":
        candidate = candidate.get("tweet")
    if not isinstance(candidate, Mapping):
        return None
    legacy = candidate.get("legacy")
    if isinstance(legacy, Mapping) and (legacy.get("id_str") or candidate.get("rest_id")):
        return candidate
    if candidate.get("id_str") and (_media(candidate) or candidate.get("full_text")):
        return candidate
    return None


def _legacy(post: Mapping[str, Any]) -> Mapping[str, Any]:
    value = post.get("legacy")
    return value if isinstance(value, Mapping) else post


def _is_retweet(post: Mapping[str, Any]) -> bool:
    """Check if a post is a retweet (sharing someone else's tweet)."""
    legacy = _legacy(post)
    return bool(legacy.get("retweeted_status_result"))


def _post_id(post: Mapping[str, Any]) -> str:
    return str(post.get("rest_id") or _legacy(post).get("id_str") or "")


def _text(post: Mapping[str, Any]) -> str:
    return " ".join(str(_legacy(post).get("full_text") or "").split())


def _title(post: Mapping[str, Any]) -> str:
    text = _text(post)
    if not text:
        return _post_id(post)
    return text if len(text) <= 100 else text[:97] + "..."


def _user(post: Mapping[str, Any]) -> Mapping[str, Any]:
    core = post.get("core")
    if isinstance(core, Mapping):
        # New API format: core.{screen_name,name} directly
        if core.get("screen_name"):
            return core
        # Legacy format: core.user_results.result.legacy
        result = core.get("user_results")
        if isinstance(result, Mapping) and isinstance(result.get("result"), Mapping):
            result = result["result"]
            legacy = result.get("legacy")
            if isinstance(legacy, Mapping):
                return legacy
    user = post.get("user")
    return user if isinstance(user, Mapping) else {}


def _author_name(post: Mapping[str, Any], fallback: str = "") -> str:
    return str(_user(post).get("name") or _username(post) or fallback or "Unknown")


def _username(post: Mapping[str, Any]) -> str:
    return str(_user(post).get("screen_name") or "")


def _media(post: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    legacy = _legacy(post)
    entities = legacy.get("extended_entities") or legacy.get("entities")
    if not isinstance(entities, Mapping) or not isinstance(entities.get("media"), list):
        return []
    return [item for item in entities["media"] if isinstance(item, Mapping)]


def _assets(post: Mapping[str, Any]) -> AssetList:
    post_id = _post_id(post)
    assets: list[Asset] = []
    for index, media in enumerate(_media(post)):
        media_id = str(media.get("id_str") or f"{post_id}:{index}")
        if media.get("type") in {"video", "animated_gif"}:
            video = media.get("video_info")
            variants = video.get("variants", []) if isinstance(video, Mapping) else []
            mp4 = [
                item
                for item in variants
                if isinstance(item, Mapping) and item.get("content_type") == "video/mp4"
            ]
            if not mp4:
                continue
            best = max(mp4, key=lambda item: int(item.get("bitrate", 0)))
            url = str(best["url"])
            assets.append(
                Asset(
                    url=url,
                    kind=AssetKind.VIDEO,
                    filename=f"{post_id}_{index + 1}.mp4",
                    metadata={
                        "asset_id": media_id,
                        "post_id": post_id,
                        "index": index,
                        "referer": f"{_X_ROOT}/",
                    },
                )
            )
            continue
        source = str(media.get("media_url_https") or media.get("media_url") or "")
        if not source:
            continue
        url = _original_image_url(source)
        extension = _image_extension(url)
        assets.append(
            Asset(
                url=url,
                kind=AssetKind.IMAGE,
                filename=f"{post_id}_{index + 1}.{extension}",
                metadata={
                    "asset_id": media_id,
                    "post_id": post_id,
                    "index": index,
                    "quality": "orig",
                    "referer": f"{_X_ROOT}/",
                },
            )
        )
    return AssetList(assets=tuple(assets))


def _original_image_url(url: str) -> str:
    parsed = urlparse(url)
    query = dict(parse_qsl(parsed.query, keep_blank_values=True))
    path = parsed.path
    extension = Path(path).suffix.lstrip(".").lower()
    if extension in {"jpg", "jpeg", "png", "webp", "gif"}:
        query["format"] = "jpg" if extension == "jpeg" else extension
        path = path[: -(len(extension) + 1)]
    query["name"] = "orig"
    return urlunparse(parsed._replace(path=path, query=urlencode(query)))


def _image_extension(url: str) -> str:
    query = dict(parse_qsl(urlparse(url).query))
    extension = str(query.get("format") or "jpg").lower()
    return extension if extension in {"jpg", "png", "webp", "gif"} else "jpg"


def _thumbnail(post: Mapping[str, Any]) -> AssetData | None:
    media = _media(post)
    if not media:
        return None
    url = str(media[0].get("media_url_https") or media[0].get("media_url") or "")
    if not url:
        return None
    return AssetData(asset_id=f"{_post_id(post)}:thumb", url=url)
