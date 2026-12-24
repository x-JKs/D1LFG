"""Desktop shell for Destiny 1 Xbox Looking for Group."""

import asyncio
import json
import os
import queue
import re
import sys
import threading
import time
import uuid
import webbrowser
from datetime import datetime
from html import escape as html_escape
from pathlib import Path
from urllib.parse import quote

import httpx
import webview

from rta import RealTimeConnection
from xbox_auth import XboxAuth

IS_NORMAL_BUILD = (
    getattr(sys, "frozen", False)
    and Path(sys.executable).name.lower() == "destinyxboxlfg.exe"
)
PORTABLE_ROOT = (
    Path(sys.executable).resolve().parent
    if getattr(sys, "frozen", False)
    else Path(__file__).resolve().parent
)
APP_DIR = (
    Path(os.environ["LOCALAPPDATA"]) / "DestinyXboxLFG"
    if IS_NORMAL_BUILD
    else PORTABLE_ROOT / "settings"
)
CONFIG_FILE = APP_DIR / "settings.json"
QUERY_URL = "https://sessiondirectory.xboxlive.com/handles/query?include=relatedInfo,roleInfo,activityInfo"
DEFAULT_NOTIFICATIONS = {
    "enabled": True,
    "mode": "all",
    "keywords": [],
    "monitor": "primary",
    "corner": "bottom_right",
}


def notification_settings(value):
    value = value if isinstance(value, dict) else {}
    raw_keywords = value.get("keywords", [])
    if isinstance(raw_keywords, str):
        raw_keywords = re.split(r"[,\n]", raw_keywords)
    if not isinstance(raw_keywords, list):
        raw_keywords = []
    keywords = list(
        dict.fromkeys(
            word.strip()[:50]
            for word in raw_keywords
            if isinstance(word, str) and word.strip()
        )
    )[:20]
    return {
        "enabled": bool(value.get("enabled", DEFAULT_NOTIFICATIONS["enabled"])),
        "mode": (
            value.get("mode") if value.get("mode") in ("all", "keywords") else "all"
        ),
        "keywords": keywords,
        "monitor": str(value.get("monitor") or "primary")[:80],
        "corner": (
            value.get("corner")
            if value.get("corner")
            in ("top_left", "top_right", "bottom_left", "bottom_right")
            else "bottom_right"
        ),
    }


def matches_notification(post, settings):
    if not settings["enabled"]:
        return False
    if settings["mode"] == "all":
        return True
    description = (post.get("description") or "").casefold()
    return any(word.casefold() in description for word in settings["keywords"])


def connected_monitors():
    import clr

    clr.AddReference("System.Windows.Forms")
    from System.Windows.Forms import Screen

    return list(Screen.AllScreens)


def toast_html(host, description, picture, corner, animations_enabled=True):
    style = """*{box-sizing:border-box}html,body{margin:0;width:100%;height:100%;overflow:hidden;font-family:Segoe UI,Arial,sans-serif;background:#18181b;color:#f3f3f4}
.toast{height:100%;border:1px solid #77777d;border-radius:14px;overflow:hidden;padding:13px 15px;box-shadow:0 8px 25px #0008;opacity:0;transform:translate(var(--enter-x),var(--enter-y));transition:opacity .30s ease,transform .32s cubic-bezier(.22,1,.36,1)}
.toast.visible{opacity:1;transform:translate(0,0)}.top_left{--enter-x:-12px;--enter-y:-12px}.top_right{--enter-x:12px;--enter-y:-12px}.bottom_left{--enter-x:-12px;--enter-y:12px}.bottom_right{--enter-x:12px;--enter-y:12px}
.label{font-size:10px;font-weight:700;letter-spacing:1px;color:#aaaab0;text-transform:uppercase;margin-bottom:10px}.row{display:flex;gap:11px;align-items:center}.avatar{width:38px;height:38px;flex:none;border-radius:50%;background:#36363b;display:grid;place-items:center;position:relative;overflow:hidden;font-weight:700}.avatar img{position:absolute;inset:0;width:100%;height:100%;object-fit:cover}.text{min-width:0}.host{font-size:11px;color:#bdbdc2;margin-bottom:4px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}.description{font-size:13px;font-weight:600;line-height:1.3;display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical;overflow:hidden}
body.no-motion .toast{transition:none;transform:none}"""
    avatar = (
        f'<img id="pic" src="{html_escape(picture, quote=True)}" alt="" onerror="this.style.display=\'none\'"'
        + ("" if picture else ' style="display:none"')
        + ">"
    )
    motion_class = "" if animations_enabled else ' class="no-motion"'
    return (
        '<!doctype html><html><head><meta charset="utf-8"><style>'
        + style
        + "</style></head><body"
        + motion_class
        + ">"
        f'<div id="toast" class="toast {corner}"><div class="label">New Destiny 1 LFG post</div>'
        f'<div class="row"><div class="avatar">?{avatar}</div><div class="text">'
        f'<div id="host" class="host">{html_escape(host)}</div>'
        f'<div id="description" class="description">{html_escape(description)}</div>'
        '</div></div></div><script>requestAnimationFrame(()=>requestAnimationFrame(()=>document.getElementById("toast").classList.add("visible")))</script></body></html>'
    )


def round_notification_window(window):
    """Clip the native popup, including its background, to the CSS radius."""
    try:
        set_rounded_region(window.native, 14)
    except Exception:
        pass


def set_rounded_region(form, radius):
    from System.Drawing import Region
    from System.Drawing.Drawing2D import GraphicsPath

    width, height = form.ClientSize.Width, form.ClientSize.Height
    diameter = radius * 2
    if width <= diameter or height <= diameter:
        return
    path = GraphicsPath()
    path.AddArc(0, 0, diameter, diameter, 180, 90)
    path.AddArc(width - diameter - 1, 0, diameter, diameter, 270, 90)
    path.AddArc(width - diameter - 1, height - diameter - 1, diameter, diameter, 0, 90)
    path.AddArc(0, height - diameter - 1, diameter, diameter, 90, 90)
    path.CloseFigure()
    old_region = form.Region
    form.Region = Region(path)
    path.Dispose()
    if old_region is not None:
        old_region.Dispose()


def load_config():
    try:
        return json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
    except Exception:
        return {}


def save_config(data):
    APP_DIR.mkdir(parents=True, exist_ok=True)
    CONFIG_FILE.write_text(json.dumps(data), encoding="utf-8")


def raid_clears_from_stats(payload):
    """Read one Destiny 1 character's Raid completion stat."""
    raid = (payload or {}).get("raid") or {}
    value = (
        ((raid.get("allTime") or {}).get("activitiesCleared") or {}).get("basic") or {}
    ).get("value")
    try:
        return max(0, int(value)) if value is not None else 0
    except (TypeError, ValueError):
        return None


def xbox_display_name(person):
    unique = str(person.get("uniqueModernGamertag") or "").strip()
    if unique:
        return unique
    modern = str(person.get("modernGamertag") or "").strip()
    suffix = str(person.get("modernGamertagSuffix") or "").strip().lstrip("#")
    if modern:
        return f"{modern}#{suffix}" if suffix else modern
    return str(person.get("gamertag") or "").strip()


def parse_posts(payload):
    output = []
    for row in payload.get("results", []):
        info = row.get("relatedInfo") or {}
        role = (((row.get("roleInfo") or {}).get("lfg") or {}).get("roles") or {}).get(
            "confirmed"
        ) or {}
        if info.get("closed"):
            continue
        description = (info.get("description") or {}).get("text") or "No description"
        output.append(
            {
                "id": str(row.get("id", "")),
                "host_xuid": str((info.get("sessionOwners") or [""])[0]),
                "host_name": "",
                "host_picture": "",
                "is_friend": False,
                "session_ref": row.get("sessionRef") or {},
                "description": description.strip(),
                "posted": info.get("postedTime") or "",
                "scheduled": info.get("scheduledTime") or "",
                "locale": (row.get("searchAttributes") or {}).get("locale") or "",
                "confirmed": role.get("count") or 0,
                "target": role.get("target") or role.get("max") or 0,
                "needs": max(
                    0,
                    (role.get("target") or role.get("max") or 0)
                    - (role.get("count") or 0),
                ),
                "tags": (row.get("searchAttributes") or {}).get("tags") or [],
            }
        )
    return output


async def legacy_gamerpics(client, people):
    """Xbox 360 raw picture URLs break with resize parameters; use the image itself."""
    candidates = {
        xuid: str(person.get("displayPicRaw") or "").split("&", 1)[0]
        for xuid, person in people.items()
        if person.get("isXbox360Gamerpic")
    }

    async def check(xuid, url):
        if not url.startswith("https://images-eds-ssl.xboxlive.com/image?url="):
            return xuid, ""
        try:
            response = await client.get(url)
            valid = response.is_success and (
                response.content.startswith(b"\x89PNG\r\n\x1a\n")
                or response.content.startswith(b"\xff\xd8\xff")
            )
            return xuid, url if valid else ""
        except httpx.HTTPError:
            return xuid, ""

    return {
        xuid: url
        for xuid, url in await asyncio.gather(
            *(check(xuid, url) for xuid, url in candidates.items())
        )
        if url
    }


class Bridge:
    def __init__(self):
        self.auth = XboxAuth()
        self.rta = RealTimeConnection(self.auth)
        self.config = load_config()
        self.config["animations_enabled"] = bool(
            self.config.get("animations_enabled", True)
        )
        self.config["seasonal_themes_enabled"] = bool(
            self.config.get("seasonal_themes_enabled", True)
        )
        self.config["seasonal_theme_mode"] = (
            self.config.get("seasonal_theme_mode", "auto")
            if self.config.get("seasonal_theme_mode")
            in {
                "auto",
                "christmas",
                "halloween",
                "winter",
                "spring",
                "summer",
                "autumn",
            }
            else "auto"
        )
        self.lock = threading.Lock()
        self.window = None
        self.config["notifications"] = notification_settings(
            self.config.get("notifications")
        )
        self.state = {
            "revision": 0,
            "phase": "starting",
            "message": "Connecting to Xbox",
            "account": "",
            "account_picture": "",
            "animations_enabled": self.config["animations_enabled"],
            "seasonal_themes_enabled": self.config["seasonal_themes_enabled"],
            "seasonal_theme_mode": self.config["seasonal_theme_mode"],
            "raid_key_configured": bool(self.config.get("bungie_api_key")),
            "interest_message": self.config.get(
                "interest_message", "Hi, I'm interested in your Destiny 1 group."
            ),
            "notifications": self.config["notifications"],
            "excluded_players": self.config.get("excluded_players", []),
            "posts": [],
            "updated": "",
            "refreshing": False,
            "refresh_error": "",
            "retry_until": 0,
            "login_code": "",
            "login_url": "",
            "applied_ids": [],
        }
        self.working = False
        self.profile_cache = {}
        self.raid_cache = {}
        self.ui_ready = False
        self.ui_updates = queue.Queue()
        self.seen_post_ids = None
        self.notification_queue = queue.Queue()
        self.notification_stop = threading.Event()
        self.active_toast = None
        self.window_fade_generation = 0
        self.window_closing = False
        self.native_fade_available = False

    def prepare_window_fade(self):
        """Prepare the full native window for the opening fade."""
        try:
            form = self.window.native
            form.Opacity = 0.0
            self.native_fade_available = True
        except Exception:
            self.native_fade_available = False
            return
        try:
            from System.Windows.Forms import FormWindowState

            def update_corners(sender=None, args=None):
                if form.WindowState == FormWindowState.Maximized:
                    old_region = form.Region
                    form.Region = None
                    if old_region is not None:
                        old_region.Dispose()
                else:
                    set_rounded_region(form, 12)

            update_corners()
            form.SizeChanged += update_corners
        except Exception:
            pass

    def _fade_window(self, end, duration, finished=None):
        self.window_fade_generation += 1
        generation = self.window_fade_generation
        if not self.native_fade_available:
            if finished:
                finished()
            return

        def run():
            try:
                from System import Action

                form = self.window.native
                start = float(form.Opacity)
                began = time.monotonic()
                while True:
                    if generation != self.window_fade_generation:
                        return
                    progress = min(
                        1.0, (time.monotonic() - began) / max(duration, 0.001)
                    )
                    eased = progress * progress * (3.0 - 2.0 * progress)
                    value = start + (end - start) * eased

                    def apply():
                        form.Opacity = value

                    form.Invoke(Action(apply))
                    if progress >= 1.0:
                        break
                    time.sleep(1 / 60)
            except Exception:
                if end > 0:
                    try:
                        form.Invoke(Action(lambda: setattr(form, "Opacity", 1.0)))
                    except Exception:
                        pass
            if finished and generation == self.window_fade_generation:
                finished()

        threading.Thread(target=run, daemon=True).start()

    def show_window(self):
        if self.window_closing:
            return
        self._fade_window(1.0, 0.32 if self.config["animations_enabled"] else 0)

    def save_raid_api_key(self, key):
        key = str(key or "").strip()
        if key and (len(key) > 128 or not re.fullmatch(r"[A-Za-z0-9_-]+", key)):
            return {"ok": False, "message": "That does not look like a Bungie API key."}
        self.config["bungie_api_key"] = key
        save_config(self.config)
        with self.lock:
            self.raid_cache.clear()
        self._set(raid_key_configured=bool(key))
        return {
            "ok": True,
            "message": "Raid stats enabled." if key else "Raid stats key removed.",
        }

    def get_raid_clears(self, players):
        key = self.config.get("bungie_api_key") or ""
        if not key:
            return {
                "error": "Add your Bungie API key in Settings to load raid clears.",
                "players": {},
            }
        if not isinstance(players, list):
            return {"error": "Invalid players.", "players": {}}
        unique = {}
        for player in players[:50]:
            if not isinstance(player, dict):
                continue
            xuid, name = (
                str(player.get("xuid") or ""),
                str(player.get("gamertag") or "").strip(),
            )
            if xuid.isdecimal() and name and len(name) <= 40:
                unique[xuid] = name

        async def task():
            output = {}
            now = time.monotonic()
            with self.lock:
                for xuid in unique:
                    cached = self.raid_cache.get(xuid)
                    if cached and cached[0] > now:
                        output[xuid] = cached[1]
            pending = [
                (xuid, name) for xuid, name in unique.items() if xuid not in output
            ]
            semaphore = asyncio.Semaphore(3)
            async with httpx.AsyncClient(timeout=15) as client:

                async def lookup(xuid, name):
                    async with semaphore:
                        try:
                            headers = {"X-API-Key": key, "Accept": "application/json"}
                            search = await client.get(
                                f"https://www.bungie.net/d1/Platform/Destiny/SearchDestinyPlayer/1/{quote(name, safe='')}/",
                                headers=headers,
                            )
                            data = search.json()
                            if data.get("ErrorCode") != 1:
                                return xuid, {
                                    "count": None,
                                    "status": "error",
                                    "message": data.get("Message")
                                    or "Bungie search failed",
                                }
                            matches = data.get("Response") or []
                            match = next(
                                (
                                    item
                                    for item in matches
                                    if str(item.get("displayName") or "").casefold()
                                    == name.casefold()
                                ),
                                None,
                            )
                            if not match:
                                return xuid, {"count": None, "status": "unavailable"}
                            membership_id = str(match.get("membershipId") or "")
                            if not membership_id.isdecimal():
                                return xuid, {"count": None, "status": "unavailable"}
                            account = await client.get(
                                f"https://www.bungie.net/d1/Platform/Destiny/Stats/Account/1/{membership_id}/",
                                headers=headers,
                            )
                            data = account.json()
                            if data.get("ErrorCode") != 1:
                                return xuid, {
                                    "count": None,
                                    "status": "error",
                                    "message": data.get("Message")
                                    or "Bungie stats failed",
                                }
                            characters = [
                                str(char.get("characterId") or "")
                                for char in (data.get("Response") or {}).get(
                                    "characters"
                                )
                                or []
                                if str(char.get("characterId") or "").isdecimal()
                            ]
                            if not characters:
                                return xuid, {"count": None, "status": "unavailable"}

                            async def character_clears(character_id):
                                response = await client.get(
                                    f"https://www.bungie.net/d1/Platform/Destiny/Stats/1/{membership_id}/{character_id}/?modes=Raid",
                                    headers=headers,
                                )
                                result = response.json()
                                if result.get("ErrorCode") != 1:
                                    raise ValueError(
                                        result.get("Message")
                                        or "Bungie raid stats failed"
                                    )
                                return raid_clears_from_stats(result.get("Response"))

                            values = await asyncio.gather(
                                *(
                                    character_clears(character_id)
                                    for character_id in characters
                                )
                            )
                            count = (
                                sum(values)
                                if all(value is not None for value in values)
                                else None
                            )
                            return xuid, {
                                "count": count,
                                "status": "ok" if count is not None else "unavailable",
                            }
                        except (httpx.HTTPError, ValueError, TypeError) as exc:
                            return xuid, {
                                "count": None,
                                "status": "error",
                                "message": str(exc)[:120],
                            }

                for xuid, value in await asyncio.gather(
                    *(lookup(xuid, name) for xuid, name in pending)
                ):
                    output[xuid] = value
                    if value["status"] != "error":
                        with self.lock:
                            self.raid_cache[xuid] = (
                                time.monotonic()
                                + (3600 if value["status"] == "ok" else 300),
                                value,
                            )
            return {"players": output}

        return asyncio.run(task())

    def get_state(self):
        with self.lock:
            return dict(self.state)

    def get_revision(self):
        with self.lock:
            return self.state["revision"]

    def _set(self, **fields):
        with self.lock:
            self.state.update(fields)
            self.state["revision"] += 1
            snapshot = dict(self.state)
            ready = self.ui_ready
        if ready:
            self.ui_updates.put(snapshot)

    def connect_ui(self):
        with self.lock:
            self.ui_ready = True
            return dict(self.state)

    def _ui_sender(self):
        while not self.notification_stop.is_set():
            try:
                snapshot = self.ui_updates.get(timeout=0.5)
            except queue.Empty:
                continue
            try:
                while True:
                    snapshot = self.ui_updates.get_nowait()
            except queue.Empty:
                pass
            try:
                self.window.run_js(
                    "receiveState(" + json.dumps(snapshot, ensure_ascii=True) + ")"
                )
            except Exception:
                pass

    def start(self):
        threading.Thread(target=self._notification_worker, daemon=True).start()
        threading.Thread(target=self._ui_sender, daemon=True).start()
        try:
            from System import Action
            from System.Drawing import Size

            form = self.window.native

            def fit_window():
                form.ClientSize = Size(form.Width, form.Height)
                form.PerformLayout()

            form.BeginInvoke(Action(fit_window))
        except Exception:
            pass
        if self.auth.state.get("msa_refresh"):
            self.rta.start()
            self.refresh()
        else:
            self._set(phase="signed_out", message="Sign in to load live Xbox posts")

    def _background(self, task, preserve_posts=False):
        if self.working:
            return False
        self.working = True

        def run():
            try:
                asyncio.run(task())
            except Exception as exc:
                if preserve_posts:
                    self._set(
                        phase="ready", refreshing=False, refresh_error=str(exc)[:200]
                    )
                else:
                    self._set(phase="error", refreshing=False, message=str(exc)[:300])
            finally:
                self.working = False

        threading.Thread(target=run, daemon=True).start()
        return True

    def begin_login(self):
        async def task():
            self._set(phase="connecting", message="Preparing Microsoft sign-in")
            async with httpx.AsyncClient(timeout=25) as client:
                info = await self.auth.start_login(client)
                self._set(
                    phase="login",
                    message="Enter this code on Microsoft's sign-in page",
                    login_code=info["user_code"],
                    login_url=info.get("verification_uri")
                    or "https://www.microsoft.com/link",
                )
                webbrowser.open(
                    info.get("verification_uri") or "https://www.microsoft.com/link"
                )
                await self.auth.finish_login(client, info)
                self.rta.start()
                self._set(
                    login_code="",
                    login_url="",
                    phase="connecting",
                    message="Signed in. Loading Xbox posts",
                )
                await self._fetch(client)

        return self._background(task)

    def sign_out(self):
        if self.working:
            return False
        self.auth.sign_out()
        self.rta.stop()
        self.rta = RealTimeConnection(self.auth)
        self.seen_post_ids = None
        with self.lock:
            self.profile_cache.clear()
        self._set(
            phase="signed_out",
            message="Sign in to load live Xbox posts",
            account="",
            account_picture="",
            posts=[],
            updated="",
            refreshing=False,
            refresh_error="",
            retry_until=0,
        )
        return True

    def refresh(self):
        if self.working or self.get_state().get("retry_until", 0) > time.time() * 1000:
            return False
        keep_current = self.get_state()["phase"] == "ready"

        async def task():
            if keep_current:
                self._set(refreshing=True, refresh_error="")
            else:
                self._set(
                    phase="connecting",
                    refreshing=True,
                    refresh_error="",
                    message="Loading Destiny posts",
                )
            async with httpx.AsyncClient(timeout=25) as client:
                await self._fetch(client)

        return self._background(task, preserve_posts=keep_current)

    async def _profiles(self, client, header, xuids):
        xuids = list(dict.fromkeys(str(xuid) for xuid in xuids if xuid))
        now = time.monotonic()
        with self.lock:
            missing = [
                xuid
                for xuid in xuids
                if xuid not in self.profile_cache or self.profile_cache[xuid][0] <= now
            ]
        if missing:
            response = await client.post(
                "https://peoplehub.xboxlive.com/users/me/people/batch/decoration/presencedetail",
                headers={
                    "Authorization": header,
                    "Accept": "application/json",
                    "Accept-Language": "en-US",
                    "x-xbl-contract-version": "5",
                },
                json={"xuids": missing},
            )
            if response.is_success:
                people = {
                    str(person.get("xuid", "")): person
                    for person in response.json().get("people", [])
                }
                legacy_pictures = await legacy_gamerpics(client, people)
                with self.lock:
                    for xuid, person in people.items():
                        picture = (person.get("displayPicRaw") or "").replace(
                            "http://", "https://", 1
                        )
                        self.profile_cache[xuid] = (
                            time.monotonic() + 600,
                            {
                                "name": xbox_display_name(person),
                                "legacy_name": person.get("gamertag") or "",
                                "picture": (
                                    legacy_pictures.get(xuid, "")
                                    if person.get("isXbox360Gamerpic")
                                    else picture
                                ),
                                "is_friend": bool(person.get("isFollowedByCaller")),
                            },
                        )
        with self.lock:
            return {
                xuid: self.profile_cache[xuid][1]
                for xuid in xuids
                if xuid in self.profile_cache
            }

    async def _fetch(self, client):
        header, gamertag, xuid = await self.auth.header(client)
        common = {
            "Authorization": header,
            "Accept": "application/json",
            "Accept-Language": "en-US",
        }
        scid = self.config.get("scid")
        if not scid:
            response = await client.get(
                f"https://titlehub.xboxlive.com/users/xuid({xuid})/titles/titlehistory/decoration/scid,image,detail?maxItems=200",
                headers={**common, "x-xbl-contract-version": "2"},
            )
            response.raise_for_status()
            titles = response.json().get("titles", [])
            matches = [
                t
                for t in titles
                if str(t.get("name", "")).casefold().strip()
                in ("destiny", "destiny: the collection")
                and t.get("serviceConfigId")
            ]
            if not matches:
                raise RuntimeError(
                    "Destiny 1 was not found in this account's game history. Launch it on Xbox, then refresh."
                )
            title = next(
                (
                    t
                    for t in matches
                    if any(
                        "XboxOne" in str(d) or "XboxSeries" in str(d)
                        for d in t.get("devices", [])
                    )
                ),
                matches[0],
            )
            scid = title["serviceConfigId"]
            self.config["scid"] = scid
            save_config(self.config)
        body = {
            "type": "search",
            "scid": scid,
            "templateName": "global(lfg)",
            "communicatePermissionRequired": True,
            "includeScheduled": True,
            "filter": "session/roles/lfg/confirmed/needs ge 1",
            "orderBy": "suggestedLfg desc",
        }
        response = await client.post(
            QUERY_URL, headers={**common, "x-xbl-contract-version": "107"}, json=body
        )
        if response.is_error:
            if response.status_code in (429, 503):
                try:
                    delay = float(
                        response.headers.get("Retry-After")
                        or response.headers.get("client-retry")
                        or 60
                    )
                except ValueError:
                    delay = 60
                self._set(
                    retry_until=int((time.time() + min(max(delay, 30), 600)) * 1000)
                )
            detail = response.text.lstrip("\ufeff").strip()
            raise RuntimeError(
                f"Xbox LFG returned {response.status_code}: {detail[:200]}"
            )
        posts = parse_posts(response.json())
        excluded_players = [
            p
            for p in self.config.get("excluded_players", [])
            if isinstance(p, dict) and p.get("xuid")
        ]
        xuids = list(
            dict.fromkeys(
                [xuid]
                + [p["host_xuid"] for p in posts if p["host_xuid"]]
                + [str(p["xuid"]) for p in excluded_players]
            )
        )
        people = await self._profiles(client, header, xuids)
        account_picture = people.get(xuid, {}).get("picture", "")
        for post in posts:
            person = people.get(post["host_xuid"], {})
            post["host_name"] = person.get("name") or "Xbox player"
            post["host_legacy_name"] = person.get("legacy_name") or post["host_name"]
            post["host_picture"] = person.get("picture") or ""
            post["is_friend"] = bool(person.get("is_friend"))
        excluded = {str(p["xuid"]) for p in excluded_players}
        displayed_exclusions = [
            {
                **p,
                "gamertag": people.get(str(p["xuid"]), {}).get("name")
                or p.get("gamertag"),
                "picture": people.get(str(p["xuid"]), {}).get("picture")
                or p.get("picture"),
            }
            for p in excluded_players
        ]
        for post in posts:
            post["is_excluded"] = post["host_xuid"] in excluded
        self._set(
            phase="ready",
            message=f"{len(posts)} open posts · auto refresh on",
            account=people.get(xuid, {}).get("name") or gamertag,
            account_picture=account_picture,
            excluded_players=displayed_exclusions,
            posts=posts,
            updated=datetime.now().astimezone().strftime("%H:%M:%S"),
            refreshing=False,
            refresh_error="",
            retry_until=0,
        )
        self._queue_new_posts(posts)

    def _queue_new_posts(self, posts):
        current_ids = {post["id"] for post in posts if post["id"]}
        if self.seen_post_ids is not None:
            settings = self.config["notifications"]
            for post in posts:
                if post["id"] not in self.seen_post_ids and matches_notification(
                    post, settings
                ):
                    self.notification_queue.put(post)
            self.seen_post_ids.update(current_ids)
        else:
            self.seen_post_ids = current_ids

    def get_monitors(self):
        try:
            return [
                {
                    "id": screen.DeviceName,
                    "label": f"Monitor {index + 1} ({screen.Bounds.Width} × {screen.Bounds.Height})"
                    + (" · Primary" if screen.Primary else ""),
                }
                for index, screen in enumerate(connected_monitors())
            ]
        except Exception:
            return []

    def save_notifications(self, value):
        if not isinstance(value, dict):
            return {"ok": False, "message": "Invalid notification settings."}
        settings = notification_settings(value)
        if (
            settings["enabled"]
            and settings["mode"] == "keywords"
            and not settings["keywords"]
        ):
            return {"ok": False, "message": "Enter at least one keyword."}
        monitors = {screen["id"] for screen in self.get_monitors()}
        if settings["monitor"] != "primary" and settings["monitor"] not in monitors:
            return {"ok": False, "message": "Choose a connected monitor."}
        self.config["notifications"] = settings
        save_config(self.config)
        self._set(notifications=settings)
        return {"ok": True, "message": "Notification settings saved."}

    def test_notification(self):
        self.notification_queue.put(
            {
                "id": "test",
                "host_name": "Destiny LFG",
                "host_picture": "",
                "description": "Test notification · This is where new posts will appear.",
            }
        )
        return {"ok": True, "message": "Test notification queued."}

    def _notification_worker(self):
        while not self.notification_stop.is_set():
            try:
                post = self.notification_queue.get(timeout=0.5)
            except queue.Empty:
                continue
            try:
                self._show_notification(post)
            except Exception:
                pass

    def _show_notification(self, post):
        screens = connected_monitors()
        if not screens:
            return
        settings = self.config["notifications"]
        screen = next((s for s in screens if s.DeviceName == settings["monitor"]), None)
        if screen is None:
            screen = next((s for s in screens if s.Primary), screens[0])
        area = screen.WorkingArea
        width, height, margin = 360, 112, 18
        x = (
            area.X + margin
            if settings["corner"].endswith("left")
            else area.Right - width - margin
        )
        y = (
            area.Y + margin
            if settings["corner"].startswith("top")
            else area.Bottom - height - margin
        )
        host = str(post.get("host_name") or "Xbox player")
        description = str(post.get("description") or "New group post")
        picture = str(post.get("host_picture") or "")
        corner = settings["corner"]
        animations_enabled = self.config["animations_enabled"]
        toast = self.active_toast
        if toast is None:
            content = toast_html(host, description, picture, corner, animations_enabled)
            toast = webview.create_window(
                "New Destiny LFG post",
                html=content,
                width=width,
                height=height,
                x=x,
                y=y,
                min_size=(width, height),
                resizable=False,
                frameless=True,
                shadow=False,
                focus=False,
                on_top=True,
                background_color="#18181b",
            )
            toast.events.before_show += round_notification_window
            self.active_toast = toast
            toast.events.shown.wait(5)
        else:
            try:
                toast.move(x, y)
                payload = json.dumps(
                    {
                        "host": host,
                        "description": description,
                        "picture": picture,
                        "corner": corner,
                        "animations_enabled": animations_enabled,
                    },
                    ensure_ascii=True,
                )
                toast.run_js(
                    "(function(p){document.body.classList.toggle('no-motion',!p.animations_enabled);let t=document.getElementById('toast');t.classList.remove('visible','top_left','top_right','bottom_left','bottom_right');t.classList.add(p.corner);document.getElementById('host').textContent=p.host;document.getElementById('description').textContent=p.description;let image=document.getElementById('pic');image.style.display=p.picture?'block':'none';if(p.picture)image.src=p.picture;})("
                    + payload
                    + ")"
                )
                toast.show()
                toast.run_js(
                    "requestAnimationFrame(()=>requestAnimationFrame(()=>document.getElementById('toast').classList.add('visible')))"
                )
            except Exception:
                try:
                    toast.destroy()
                except Exception:
                    pass
                self.active_toast = None
                return self._show_notification(post)
        self.notification_stop.wait(6)
        if not self.notification_stop.is_set():
            try:
                toast.run_js(
                    "document.getElementById('toast').classList.remove('visible')"
                )
            except Exception:
                pass
            self.notification_stop.wait(0.32 if animations_enabled else 0)
            if not self.notification_stop.is_set():
                toast.hide()

    def search_players(self, query):
        if not isinstance(query, str) or len(query.strip()) < 2:
            return []
        query = query.strip()[:30]

        async def task():
            async with httpx.AsyncClient(timeout=15) as client:
                header, _, _ = await self.auth.header(client)
                results = []
                response = await client.get(
                    "https://peoplehub.xboxlive.com/users/me/people/search/decoration/detail,preferredColor",
                    params={"q": query, "maxItems": 12},
                    headers={
                        "Authorization": header,
                        "Accept": "application/json",
                        "Accept-Language": "en-US",
                        "x-xbl-contract-version": "3",
                    },
                )
                if response.is_success:
                    matches = [
                        person
                        for person in response.json().get("people", [])
                        if isinstance(person, dict)
                        and str(person.get("xuid") or "").isdecimal()
                    ]
                    profiles = await self._profiles(
                        client, header, [person["xuid"] for person in matches]
                    )
                    for person in matches:
                        xuid = str(person["xuid"])
                        profile = profiles.get(xuid, {})
                        results.append(
                            {
                                "xuid": xuid,
                                "gamertag": profile.get("name")
                                or xbox_display_name(person)
                                or query,
                                "picture": profile.get("picture") or "",
                            }
                        )
                with self.lock:
                    posts = list(self.state["posts"])
                for post in posts:
                    if (
                        query.casefold() in post["host_name"].casefold()
                        and post["host_xuid"]
                        and not any(p["xuid"] == post["host_xuid"] for p in results)
                    ):
                        results.append(
                            {
                                "xuid": post["host_xuid"],
                                "gamertag": post["host_name"],
                                "picture": post["host_picture"],
                            }
                        )
                return results[:12]

        return asyncio.run(task())

    def _update_excluded(self, players):
        self.config["excluded_players"] = players
        save_config(self.config)
        excluded = {p["xuid"] for p in players}
        with self.lock:
            posts = [
                {**p, "is_excluded": p["host_xuid"] in excluded}
                for p in self.state["posts"]
            ]
        self._set(excluded_players=players, posts=posts)

    def add_excluded_player(self, player):
        if not isinstance(player, dict):
            return {"ok": False, "message": "Choose a player from the results."}
        xuid = str(player.get("xuid", ""))
        if not xuid.isdecimal() or len(xuid) > 20:
            return {"ok": False, "message": "Invalid Xbox player."}
        players = list(self.config.get("excluded_players", []))
        if any(p.get("xuid") == xuid for p in players):
            return {"ok": True, "message": "Already on your list."}
        players.append(
            {
                "xuid": xuid,
                "gamertag": str(player.get("gamertag") or "Xbox player")[:40],
                "picture": str(player.get("picture") or "")[:1000],
            }
        )
        self._update_excluded(players)
        return {"ok": True, "message": "Player added."}

    def remove_excluded_player(self, xuid):
        players = [
            p
            for p in self.config.get("excluded_players", [])
            if p.get("xuid") != str(xuid)
        ]
        self._update_excluded(players)
        return {"ok": True, "message": "Player removed."}

    def save_interest_message(self, message):
        if not isinstance(message, str):
            return {"ok": False, "message": "Message must be text."}
        message = message.strip()
        if len(message) > 1000:
            return {"ok": False, "message": "Keep the message under 1,000 characters."}
        self.config["interest_message"] = message
        save_config(self.config)
        self._set(interest_message=message)
        return {"ok": True, "message": "Saved."}

    def save_animations(self, enabled):
        if not isinstance(enabled, bool):
            return {"ok": False, "message": "Invalid animation setting."}
        self.config["animations_enabled"] = enabled
        save_config(self.config)
        self._set(animations_enabled=enabled)
        return {"ok": True, "message": "Animation setting saved."}

    def save_seasonal_themes(self, enabled):
        if not isinstance(enabled, bool):
            return {"ok": False, "message": "Invalid seasonal theme setting."}
        self.config["seasonal_themes_enabled"] = enabled
        save_config(self.config)
        self._set(seasonal_themes_enabled=enabled)
        return {
            "ok": True,
            "message": "Seasonal themes " + ("on." if enabled else "off."),
        }

    def save_seasonal_theme_mode(self, mode):
        if mode not in {
            "auto",
            "christmas",
            "halloween",
            "winter",
            "spring",
            "summer",
            "autumn",
        }:
            return {"ok": False, "message": "Choose a valid seasonal theme."}
        self.config["seasonal_theme_mode"] = mode
        save_config(self.config)
        self._set(seasonal_theme_mode=mode)
        return {"ok": True, "message": "Theme changed."}

    def get_roster(self, handle_id):
        async def task():
            async with httpx.AsyncClient(timeout=20) as client:
                header, _, _ = await self.auth.header(client)
                return await self._fetch_roster(client, header, handle_id)

        return asyncio.run(task())

    def get_detail(self, handle_id):
        async def task():
            async with httpx.AsyncClient(timeout=25) as client:
                header, _, _ = await self.auth.header(client)
                headers = {
                    "Authorization": header,
                    "Accept": "application/json",
                    "Accept-Language": "en-US",
                    "x-xbl-contract-version": "107",
                }
                response = await client.get(
                    f"https://sessiondirectory.xboxlive.com/handles/{handle_id}?include=relatedInfo,roleInfo,activityInfo",
                    headers=headers,
                )
                if response.is_error:
                    raise RuntimeError(
                        f"Post is no longer available ({response.status_code})"
                    )
                found = parse_posts({"results": [response.json()]})
                if not found:
                    raise RuntimeError("This post has closed")
                detail = found[0]
                with self.lock:
                    original = next(
                        (p for p in self.state["posts"] if p["id"] == handle_id), None
                    )
                if original:
                    detail["host_name"] = original["host_name"]
                    detail["host_legacy_name"] = (
                        original.get("host_legacy_name") or original["host_name"]
                    )
                    detail["host_picture"] = original["host_picture"]
                    detail["is_friend"] = original["is_friend"]
                    detail["is_excluded"] = original.get("is_excluded", False)
                roster = await self._fetch_roster(client, header, handle_id)
                detail["confirmed_players"] = roster["confirmed_players"]
                if roster["target"]:
                    detail["target"] = roster["target"]
                    detail["needs"] = roster["needs"]
                return detail

        return asyncio.run(task())

    def apply_interest(self, handle_id):
        async def task():
            self.rta.start()
            connected = await asyncio.to_thread(self.rta.ready.wait, 15)
            if not connected or not self.rta.connection_id:
                raise RuntimeError(
                    "Could not connect to Xbox's live service. Try again."
                )
            async with httpx.AsyncClient(timeout=25) as client:
                header, _, xuid = await self.auth.header(client)
                handle_response = await client.get(
                    f"https://sessiondirectory.xboxlive.com/handles/{handle_id}?include=relatedInfo,roleInfo,activityInfo",
                    headers={
                        "Authorization": header,
                        "Accept": "application/json",
                        "Accept-Language": "en-US",
                        "x-xbl-contract-version": "107",
                    },
                )
                if handle_response.is_error:
                    raise RuntimeError("This post is no longer available.")
                current = parse_posts({"results": [handle_response.json()]})
                if not current:
                    raise RuntimeError("This post has closed.")
                host_xuid = current[0]["host_xuid"]
                member = {
                    "constants": {"system": {"xuid": xuid, "initialize": True}},
                    "properties": {
                        "system": {
                            "active": True,
                            "connection": self.rta.connection_id,
                            "subscription": {
                                "id": str(uuid.uuid4()),
                                "changeTypes": [
                                    "memberslist",
                                    "membersstatus",
                                    "joinability",
                                    "customproperty",
                                    "memberscustomproperty",
                                    "roles",
                                    "scheduledtime",
                                ],
                            },
                        }
                    },
                }
                url = (
                    f"https://sessiondirectory.xboxlive.com/handles/{handle_id}/session"
                )
                response = await client.put(
                    url,
                    headers={
                        "Authorization": header,
                        "Accept": "application/json",
                        "Accept-Language": "en-US",
                        "Content-Type": "application/json",
                        "x-xbl-contract-version": "107",
                    },
                    json={"members": {"me": member}},
                )
                if response.is_error:
                    raise RuntimeError(
                        f"Xbox could not send your request ({response.status_code}): {response.text.lstrip(chr(65279))[:180]}"
                    )
                interest_message = self.config.get(
                    "interest_message", "Hi, I'm interested in your Destiny 1 group."
                ).strip()
                dm_error = ""
                if interest_message:
                    if not host_xuid or host_xuid == xuid:
                        dm_error = "The host could not be identified for the message."
                    else:
                        dm_url = f"https://xblmessaging.xboxlive.com/network/xbox/users/me/conversations/users/xuid({host_xuid})"
                        dm = await client.post(
                            dm_url,
                            headers={
                                "Authorization": header,
                                "Accept": "application/json",
                                "Accept-Language": "en-US",
                                "x-xbl-contract-version": "1",
                            },
                            json={
                                "parts": [
                                    {
                                        "contentType": "text",
                                        "version": 0,
                                        "text": interest_message,
                                    }
                                ]
                            },
                        )
                        if dm.is_error:
                            dm_error = f"Xbox message failed ({dm.status_code})."
            with self.lock:
                applied = set(self.state["applied_ids"])
                applied.add(handle_id)
            self._set(applied_ids=list(applied))
            if dm_error:
                return {
                    "ok": True,
                    "message": f"Interest sent, but {dm_error} Keep the app open while waiting.",
                }
            return {
                "ok": True,
                "message": "Interest sent"
                + (" with your saved message" if interest_message else "")
                + ". Keep the app open while waiting for the host.",
            }

        try:
            return asyncio.run(task())
        except Exception as exc:
            return {"ok": False, "message": str(exc)}

    def minimize(self):
        self.window.minimize()

    def maximize(self):
        self.window.maximize()

    def restore(self):
        self.window.restore()

    def stop_background(self):
        self.notification_stop.set()
        if self.active_toast is not None:
            try:
                self.active_toast.destroy()
            except Exception:
                pass
            self.active_toast = None

    def close(self):
        if self.window_closing:
            return
        self.window_closing = True

        def finish():
            self.stop_background()
            self.rta.stop()
            self.window.destroy()

        self._fade_window(0.0, 0.26 if self.config["animations_enabled"] else 0, finish)


class Api:
    """Keep only explicit controls visible to the webview bridge."""

    def __init__(self, bridge):
        self._bridge = bridge

    def get_state(self):
        return self._bridge.get_state()

    def get_revision(self):
        return self._bridge.get_revision()

    def connect_ui(self):
        return self._bridge.connect_ui()

    def begin_login(self):
        return self._bridge.begin_login()

    def sign_out(self):
        return self._bridge.sign_out()

    def refresh(self):
        return self._bridge.refresh()

    def get_detail(self, handle_id):
        return self._bridge.get_detail(handle_id)

    def get_roster(self, handle_id):
        return self._bridge.get_roster(handle_id)

    def get_raid_clears(self, players):
        return self._bridge.get_raid_clears(players)

    def save_raid_api_key(self, key):
        return self._bridge.save_raid_api_key(key)

    def apply_interest(self, handle_id):
        return self._bridge.apply_interest(handle_id)

    def save_interest_message(self, message):
        return self._bridge.save_interest_message(message)

    def save_animations(self, enabled):
        return self._bridge.save_animations(enabled)

    def save_seasonal_themes(self, enabled):
        return self._bridge.save_seasonal_themes(enabled)

    def save_seasonal_theme_mode(self, mode):
        return self._bridge.save_seasonal_theme_mode(mode)

    def search_players(self, query):
        return self._bridge.search_players(query)

    def add_excluded_player(self, player):
        return self._bridge.add_excluded_player(player)

    def remove_excluded_player(self, xuid):
        return self._bridge.remove_excluded_player(xuid)

    def get_monitors(self):
        return self._bridge.get_monitors()

    def save_notifications(self, settings):
        return self._bridge.save_notifications(settings)

    def test_notification(self):
        return self._bridge.test_notification()

    def minimize(self):
        return self._bridge.minimize()

    def maximize(self):
        return self._bridge.maximize()

    def restore(self):
        return self._bridge.restore()

    def close(self):
        return self._bridge.close()

    def show_window(self):
        return self._bridge.show_window()


def main():
    bridge = Bridge()
    html_file = Path(getattr(sys, "_MEIPASS", Path(__file__).parent)) / "index.html"
    bridge.window = webview.create_window(
        "Destiny Xbox LFG",
        html_file.as_uri(),
        js_api=Api(bridge),
        width=1140,
        height=760,
        min_size=(800, 550),
        frameless=True,
        easy_drag=False,
        shadow=False,
        background_color="#0b0b0c",
    )
    bridge.window.events.before_show += bridge.prepare_window_fade
    bridge.window.events.closed += bridge.stop_background
    webview_options = (
        {} if IS_NORMAL_BUILD else {"storage_path": str(APP_DIR / "webview")}
    )
    webview.start(bridge.start, gui="edgechromium", debug=False, **webview_options)


if __name__ == "__main__":
    main()
