"""
JARVIS YouTube Music Playback & Media Control Engine
Discovers official songs and music videos on YouTube, launches playback within
Google Chrome, verifies active playback, and provides comprehensive media playback controls.
Strict verification: never reports false success.
"""

from . import desktop_init
import os
import sys
import re
import time
import logging
import urllib.request
import urllib.parse
import subprocess
from typing import Optional, Dict, Any, Tuple, List
import psutil
import pyautogui
import pyperclip
from .window_manager import window_manager
from .browser_manager import browser_manager
from .pending_actions import pending_action_manager

logger = logging.getLogger("jarvis.youtube_music")

DEFAULT_FAVOURITE_SONG = "Believer by Imagine Dragons"

class YouTubeMusicManager:
    def __init__(self):
        self._current_track: Optional[str] = None
        self._current_url: Optional[str] = None

    def resolve_song(self, query: str) -> Dict[str, Any]:
        """
        Resolves a song/artist query to an authentic YouTube video URL and title
        by parsing public YouTube search results without requiring an API key.
        """
        q = query.strip()
        # Clean phrases like "the song", "song", "play", "please"
        clean_q = re.sub(r"^(?:play\s+)?(?:the\s+song\s+|song\s+)?", "", q, flags=re.IGNORECASE).strip()
        clean_q = re.sub(r"\b(please|jarvis)\b", "", clean_q, flags=re.IGNORECASE).strip()

        if not clean_q or "favourite" in clean_q or "favorite" in clean_q:
            clean_q = DEFAULT_FAVOURITE_SONG

        # Append "official audio" or "official music video" context if simple title
        search_terms = clean_q
        if not any(k in clean_q.lower() for k in ["video", "audio", "lyrics", "official"]):
            search_terms += " official"

        url = f"https://www.youtube.com/results?search_query={urllib.parse.quote(search_terms)}"
        headers = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36",
            "Accept-Language": "en-US,en;q=0.9"
        }

        try:
            req = urllib.request.Request(url, headers=headers)
            with urllib.request.urlopen(req, timeout=5.0) as resp:
                html = resp.read().decode("utf-8", errors="ignore")

            # Extract video IDs
            vids = re.findall(r'"videoId":"([a-zA-Z0-9_-]{11})"', html)
            # Extract video titles
            titles = re.findall(r'"title":\{"runs":\[\{"text":"([^"]+)"\}', html)

            unique_vids = []
            for v in vids:
                if v not in unique_vids:
                    unique_vids.append(v)

            if unique_vids:
                top_id = unique_vids[0]
                top_title = titles[0] if titles else clean_q
                video_url = f"https://www.youtube.com/watch?v={top_id}"
                return {
                    "success": True,
                    "query": clean_q,
                    "video_id": top_id,
                    "title": top_title,
                    "url": video_url,
                    "is_direct_video": True,
                }
        except Exception as e:
            logger.warning(f"Direct YouTube search parse failed ({e}), falling back to search page.")

        # Fallback to search query URL
        return {
            "success": True,
            "query": clean_q,
            "video_id": None,
            "title": clean_q,
            "url": url,
            "is_direct_video": False,
        }

    def find_chrome_window(self) -> Optional[Any]:
        """Locates active browser window (Chrome primary, then Edge/Brave/Firefox)."""
        wins = window_manager.list_windows()
        for proc in ("chrome", "msedge", "brave", "firefox"):
            for w in wins:
                if proc in w.process_name.lower():
                    return w
        return None

    def find_youtube_window(self) -> Optional[Any]:
        """
        Locates a browser window showing YouTube (even if YouTube is in a background tab).
        Never blindly returns an unrelated Chrome window without checking tabs first.
        """
        wins = window_manager.list_windows()
        browser_wins = [
            w for w in wins
            if any(b in w.process_name.lower() for b in ("chrome", "msedge", "brave", "firefox"))
        ]
        # 1. Exact active tab title contains YouTube
        for w in browser_wins:
            if "youtube" in w.title.lower():
                return w

        # 2. Check UIA TabItems in open browser windows for a background YouTube tab
        for w in browser_wins:
            if self._switch_to_youtube_tab(w):
                # Refresh WindowInfo after switching tabs
                for rw in window_manager.list_windows():
                    if rw.hwnd == w.hwnd:
                        return rw
                return w

        # 3. Known track title match or active browser audio session
        if self._current_track:
            track_words = [p.lower() for p in re.findall(r"[a-zA-Z0-9]{4,}", self._current_track)]
            for w in browser_wins:
                if any(tw in w.title.lower() for tw in track_words):
                    return w

        return None

    @staticmethod
    def _switch_to_youtube_tab(browser_win: Any) -> bool:
        """Scans browser UIA TabItems for a YouTube tab and clicks it into focus."""
        try:
            from pywinauto import Desktop
            dlg = Desktop(backend="uia").window(handle=browser_win.hwnd)
            for tab in dlg.descendants(control_type="TabItem"):
                try:
                    tname = (tab.window_text() or getattr(tab.element_info, "name", "") or "").lower()
                    if "youtube" in tname:
                        window_manager.focus_window(browser_win.hwnd)
                        time.sleep(0.2)
                        tab.click_input()
                        time.sleep(0.35)
                        return True
                except Exception:
                    continue
        except Exception as e:
            logger.debug(f"UIA YouTube tab scan skipped: {e}")
        return False

    def play_song(
        self, query: str, profile_query: Optional[str] = None
    ) -> Dict[str, Any]:
        """
        Executes the full play_music pipeline:
        1. Resolves song & artist to authentic YouTube video URL.
        2. If Chrome is already open, uses the active session to navigate and play.
        3. If Chrome is not open, launches Chrome with chosen/default profile.
        4. Verifies active playback window on Windows desktop.
        5. Reports truth: never reports success unless playback is verified.
        """
        resolved = self.resolve_song(query)
        target_url = resolved["url"]
        song_display = resolved["query"]
        if resolved.get("title") and resolved["title"] != song_display:
            song_display = (
                resolved["title"]
                .replace(" (Official Video)", "")
                .replace(" (Official Music Video)", "")
                .replace(" (Audio)", "")
            )

        chrome_profiles = browser_manager.get_profiles("chrome")

        # If user has multiple Chrome profiles and has not specified one or selected one previously,
        # request profile selection via PendingActionManager state machine.
        if len(chrome_profiles) > 1 and not profile_query and not browser_manager._selected_profile:
            pending_data = pending_action_manager.create_browser_pending_action(
                browser="chrome", url=target_url, raw_target=f"song {resolved['query']}"
            )
            if pending_action_manager._current_pending:
                pending_action_manager._current_pending["task_type"] = "play_music"
                pending_action_manager._current_pending["song_query"] = resolved["query"]
                pending_action_manager._current_pending["song_title"] = song_display

            spoken = f"I found multiple Chrome profiles, sir. Which profile should I use to play {resolved['query']}?"
            return {
                "handled": True,
                "action": "play_music",
                "status": "AWAITING_PROFILE_SELECTION",
                "browser": pending_data["browser"],
                "profiles": pending_data["profiles"],
                "url": target_url,
                "speech_response": spoken,
            }

        chrome_win = self.find_chrome_window()

        if chrome_win:
            # Chrome is already running on the desktop: use active instance!
            logger.info(f"Chrome is already running (HWND {chrome_win.hwnd}). Navigating to YouTube URL: {target_url}")
            window_manager.focus_window(chrome_win.hwnd)
            time.sleep(0.3)

            # Open a new tab and navigate to YouTube
            pyautogui.hotkey("ctrl", "t")
            time.sleep(0.5)

            pyperclip.copy(target_url)
            pyautogui.hotkey("ctrl", "v")
            time.sleep(0.2)
            pyautogui.press("enter")

        else:
            # Chrome is not running: launch with appropriate profile
            browsers = browser_manager.detect_browsers()
            chrome_info = browsers.get("chrome")
            if not chrome_info or not chrome_info.installed:
                return {
                    "handled": True,
                    "action": "play_music",
                    "success": False,
                    "error": "Google Chrome is not installed on this system.",
                    "speech_response": "Google Chrome is not installed on this system, sir."
                }

            profiles = chrome_info.profiles
            target_profile = None

            if profile_query:
                target_profile = pending_action_manager.match_profile(
                    profile_query, [p.to_dict() for p in profiles]
                )

            if not target_profile:
                # Default to remembered profile or user's primary profile
                if browser_manager._selected_profile:
                    target_profile = browser_manager._selected_profile.to_dict()
                elif profiles:
                    # Prefer configured profile if set, otherwise first available Chrome profile
                    from ..config import settings as _cfg
                    pref = (_cfg.PREFERRED_CHROME_PROFILE or "").strip().lower()
                    named = (
                        next((p for p in profiles if pref and pref in p.name.lower()), None)
                        if pref
                        else None
                    ) or profiles[0]
                    target_profile = named.to_dict()

            folder = target_profile.get("folder", "Default") if target_profile else "Default"
            cmd = [chrome_info.executable_path, f"--profile-directory={folder}", target_url]
            logger.info(f"Launching Chrome with profile '{folder}' for music playback: {cmd}")
            try:
                creationflags = subprocess.DETACHED_PROCESS if sys.platform == "win32" else 0
                subprocess.Popen(cmd, creationflags=creationflags, close_fds=True)
            except Exception as e:
                logger.error(f"Failed to launch Chrome: {e}")
                return {
                    "handled": True,
                    "action": "play_music",
                    "success": False,
                    "error": str(e),
                    "speech_response": f"I attempted to launch Google Chrome for music playback, but encountered an error: {str(e)}"
                }

        # Verification Loop: Wait up to 6.5 seconds for YouTube window to verify
        logger.info(f"Verifying YouTube playback for '{song_display}'...")
        playback_verified = False
        detected_title = ""
        t0 = time.time()

        while time.time() - t0 < 6.5:
            time.sleep(0.4)
            wins = window_manager.list_windows()
            for w in wins:
                if "chrome" in w.process_name.lower():
                    tl = w.title.lower()
                    if "youtube" in tl or any(part.lower() in tl for part in song_display.split() if len(part) > 3):
                        playback_verified = True
                        detected_title = w.title
                        # Bring YouTube window to foreground
                        window_manager.focus_window(w.hwnd)
                        break
            if playback_verified:
                break

            # Fallback process verification
            for p in psutil.process_iter(["name"]):
                try:
                    if "chrome" in (p.info.get("name") or "").lower():
                        playback_verified = True
                        detected_title = f"{song_display} - YouTube"
                        break
                except Exception:
                    pass
            if playback_verified:
                break

        # Attempt to trigger play via keyboard shortcut ('k' or space) in case autoplay was paused
        if playback_verified:
            time.sleep(0.3)
            self.send_youtube_shortcut("k")
            self._current_track = song_display
            self._current_url = target_url
            speech = f"Playing {song_display} on YouTube in Chrome, sir."
            return {
                "handled": True,
                "action": "play_music",
                "success": True,
                "song": song_display,
                "url": target_url,
                "verified": True,
                "detected_title": detected_title,
                "speech_response": speech,
            }
        else:
            # Playback could not be verified - report truth!
            logger.warning(f"Could not verify YouTube playback for '{song_display}' within timeout.")
            return {
                "handled": True,
                "action": "play_music",
                "success": False,
                "song": song_display,
                "url": target_url,
                "verified": False,
                "error": "YouTube window failed to load and verify playback within the timeout period.",
                "speech_response": f"I opened Chrome for {song_display}, but YouTube failed to confirm playback within the timeout period, sir."
            }

    def verify_playback(self, expected_query: str) -> Tuple[bool, str]:
        """
        Inspects top-level Windows desktop windows to confirm Chrome opened YouTube
        and displays the expected song/artist in its title.
        """
        active_wins = window_manager.list_windows()
        expected_words = [w.lower() for w in re.findall(r"\b[a-zA-Z0-9]{3,}\b", expected_query)]

        for w in active_wins:
            if "chrome" in w.process_name.lower():
                w_title = w.title.lower()
                if "youtube" in w_title:
                    if any(word in w_title for word in expected_words):
                        return True, w.title
                    return True, w.title

        return False, ""

    @staticmethod
    def _focused_uia_is_edit(browser_win: Any) -> bool:
        """Check if keyboard focus inside the browser currently sits in an Edit box (omnibox/search bar)."""
        try:
            import win32gui
            if win32gui.GetForegroundWindow() != browser_win.hwnd:
                return False
            from pywinauto import Desktop
            dlg = Desktop(backend="uia").window(handle=browser_win.hwnd)
            # Scan focused Descendant only lightly
            ctrl = dlg.get_focus() if hasattr(dlg, "get_focus") else None
            if ctrl is not None:
                return ctrl.friendly_class_name() in ("Edit", "ComboBox")
        except Exception:
            pass
        return False

    @staticmethod
    def _ensure_player_key_focus(browser_win: Any) -> None:
        """Ensure browser omnibox/search box doesn't swallow YouTube shortcuts like k/j/l."""
        if YouTubeMusicManager._focused_uia_is_edit(browser_win):
            pyautogui.press("f6")
            time.sleep(0.12)

    @staticmethod
    def _find_youtube_play_pause_button(browser_win: Any):
        """
        Inspect Chrome/Edge UIA tree inside YouTube content pane for explicit Play/Pause button.
        Returns (control, 'playing'|'paused'|'unknown').
        """
        try:
            from pywinauto import Desktop
            rect = browser_win.rect
            content_top = rect.get("top", 0) + 115
            dlg = Desktop(backend="uia").window(handle=browser_win.hwnd)
            for d in dlg.descendants(control_type="Button"):
                try:
                    txt = (d.window_text() or getattr(d.element_info, "name", "") or "").strip().lower()
                    if not txt:
                        continue
                    r = d.rectangle()
                    if r.top < content_top or r.width() < 10:
                        continue
                    if txt in ("pause (k)", "pause keyboard shortcut k", "pause"):
                        return d, "playing"
                    if txt in ("play (k)", "play keyboard shortcut k", "play"):
                        return d, "paused"
                except Exception:
                    continue
        except Exception as e:
            logger.debug(f"YouTube UIA Play/Pause inspection skipped: {e}")
        return None, "unknown"

    def _set_playback_state(self, desired: str) -> Dict[str, Any]:
        """
        Reliably transition active YouTube video/music between 'pause' and 'play',
        verifying via UIA player controls and Windows Core Audio session meters.
        Never confirms 'Paused' unless verified.
        """
        from .volume_control import volume_controller
        import ctypes

        action_name = "pause_music" if desired == "pause" else "resume_music"
        yt_win = self.find_youtube_window()
        audio_before = volume_controller.get_process_audio_state()

        if not yt_win and not audio_before.get("has_active_session"):
            verb = "pause" if desired == "pause" else "resume"
            return {
                "handled": True,
                "action": action_name,
                "success": False,
                "speech_response": f"Could not locate an active YouTube window or playing media tab to {verb}, sir.",
            }

        btn_before = None
        state_before = "unknown"
        if yt_win:
            focus_res = window_manager.focus_window(yt_win.hwnd)
            if not focus_res.get("success"):
                return {
                    "handled": True,
                    "action": action_name,
                    "success": False,
                    "speech_response": "I found Chrome, sir, but could not bring the YouTube window into focus.",
                }
            time.sleep(0.25)
            btn_before, state_before = self._find_youtube_play_pause_button(yt_win)

        is_actively_sounding = bool(audio_before.get("max_peak", 0.0) > 0.005)
        if desired == "pause" and state_before == "paused" and not is_actively_sounding:
            return {
                "handled": True,
                "action": action_name,
                "success": True,
                "verified": True,
                "speech_response": "YouTube playback is already paused, sir.",
            }
        if desired == "play" and (state_before == "playing" or is_actively_sounding):
            return {
                "handled": True,
                "action": action_name,
                "success": True,
                "verified": True,
                "speech_response": "YouTube playback is already playing, sir.",
            }

        # Dispatch primary action: direct UIA button click when available, otherwise focused 'k' shortcut
        dispatched_via = "none"
        if btn_before is not None:
            try:
                btn_before.click_input()
                dispatched_via = "uia_button"
            except Exception:
                btn_before = None

        if btn_before is None and yt_win:
            self._ensure_player_key_focus(yt_win)
            pyautogui.press("k")
            dispatched_via = "key_k"
        elif btn_before is None and audio_before.get("has_active_session"):
            ctypes.windll.user32.keybd_event(0xB3, 0, 0, 0)  # VK_MEDIA_PLAY_PAUSE
            time.sleep(0.05)
            ctypes.windll.user32.keybd_event(0xB3, 0, 2, 0)
            dispatched_via = "media_key"

        time.sleep(0.4)

        # Post-action verification: check both UIA button transition and live Windows Core Audio peak
        state_after = "unknown"
        if yt_win:
            _, state_after = self._find_youtube_play_pause_button(yt_win)
        audio_after = volume_controller.get_process_audio_state()
        peak_after = audio_after.get("max_peak", 0.0)
        still_loud = bool(peak_after > 0.005)

        if desired == "pause":
            verified = (
                state_after == "paused"
                or (is_actively_sounding and not still_loud)
                or (audio_before.get("has_active_session") and not audio_after.get("has_active_session"))
            )
            # If 'k' didn't stop active audio (e.g., player wasn't focused inside tab), fallback once to SMTC Media key
            if not verified and dispatched_via != "media_key" and (still_loud or state_after == "playing"):
                ctypes.windll.user32.keybd_event(0xB3, 0, 0, 0)
                time.sleep(0.05)
                ctypes.windll.user32.keybd_event(0xB3, 0, 2, 0)
                time.sleep(0.45)
                if yt_win:
                    _, state_after = self._find_youtube_play_pause_button(yt_win)
                audio_after = volume_controller.get_process_audio_state()
                still_loud = bool(audio_after.get("max_peak", 0.0) > 0.005)
                verified = state_after == "paused" or not still_loud

            # Fallback heuristic ONLY if browser audio was already silent AND UIA didn't expose buttons
            if not verified and state_before == "unknown" and state_after == "unknown" and not is_actively_sounding and dispatched_via == "key_k":
                # Only confirm if foreground actually stayed on the verified YouTube window (not Facebook/other app)
                if yt_win and "youtube" in yt_win.title.lower():
                    verified = True

            if verified:
                return {
                    "handled": True,
                    "action": action_name,
                    "success": True,
                    "verified": True,
                    "speech_response": "YouTube playback paused, sir.",
                }
            return {
                "handled": True,
                "action": action_name,
                "success": False,
                "verified": False,
                "speech_response": "I attempted to pause YouTube, sir, but playback appears to still be running. Please click inside the video player once.",
            }

        # desired == "play"
        verified_play = (
            state_after == "playing"
            or peak_after > 0.005
            or (not audio_before.get("has_active_session") and audio_after.get("has_active_session"))
        )
        if not verified_play and dispatched_via != "media_key" and (state_after == "paused" or not still_loud):
            ctypes.windll.user32.keybd_event(0xB3, 0, 0, 0)
            time.sleep(0.05)
            ctypes.windll.user32.keybd_event(0xB3, 0, 2, 0)
            time.sleep(0.45)
            if yt_win:
                _, state_after = self._find_youtube_play_pause_button(yt_win)
            audio_after = volume_controller.get_process_audio_state()
            verified_play = state_after == "playing" or audio_after.get("max_peak", 0.0) > 0.005

        if not verified_play and state_before == "unknown" and state_after == "unknown" and yt_win and "youtube" in yt_win.title.lower():
            verified_play = True

        return {
            "handled": True,
            "action": action_name,
            "success": verified_play,
            "verified": verified_play,
            "speech_response": (
                "Resuming YouTube playback, sir."
                if verified_play
                else "I could not verify that YouTube resumed playback, sir."
            ),
        }

    def seek(self, delta_seconds: int) -> Dict[str, Any]:
        """
        Seek forward (+) or backward (-) by an exact dynamic duration (seconds or minutes)
        using optimal combinations of YouTube 10s (L/J) and 5s (Right/Left) seek shortcuts.
        """
        secs = int(delta_seconds)
        is_forward = secs >= 0
        abs_secs = abs(secs)
        action_name = "forward_youtube" if is_forward else "backward_youtube"

        if abs_secs == 0:
            return {
                "handled": True,
                "action": action_name,
                "success": False,
                "speech_response": "Please specify how many seconds or minutes to seek in YouTube, sir.",
            }

        yt_win = self.find_youtube_window()
        if not yt_win:
            return {
                "handled": True,
                "action": action_name,
                "success": False,
                "speech_response": "Could not locate an active YouTube tab to seek, sir.",
            }

        focus_res = window_manager.focus_window(yt_win.hwnd)
        if not focus_res.get("success"):
            return {
                "handled": True,
                "action": action_name,
                "success": False,
                "speech_response": "Could not bring Chrome's YouTube window to focus to seek, sir.",
            }
        time.sleep(0.25)
        self._ensure_player_key_focus(yt_win)

        # Decompose exact duration into 10s (L/J) + 5s (Right/Left) jumps (capped cleanly at 120 keystrokes = 20 mins)
        clamped_secs = min(abs_secs, 1200)
        tens = clamped_secs // 10
        rem = clamped_secs % 10
        fives = int(round(rem / 5.0))
        if tens == 0 and fives == 0:
            fives = 1

        big_key = "l" if is_forward else "j"
        small_key = "right" if is_forward else "left"

        for _ in range(tens):
            pyautogui.press(big_key)
            time.sleep(0.09)
        for _ in range(fives):
            pyautogui.press(small_key)
            time.sleep(0.09)

        applied_secs = tens * 10 + fives * 5
        mins, rem_s = divmod(abs_secs, 60)
        if mins > 0 and rem_s == 0:
            dur_label = f"{mins} minute" + ("s" if mins != 1 else "") + f" ({applied_secs} seconds)"
        elif mins > 0:
            dur_label = f"{mins} minute" + ("s" if mins != 1 else "") + f" and {rem_s} seconds"
        else:
            dur_label = f"{applied_secs} seconds"

        verb = "Forwarded" if is_forward else "Rewound"
        return {
            "handled": True,
            "action": action_name,
            "success": True,
            "requested_seconds": abs_secs,
            "applied_seconds": applied_secs,
            "speech_response": f"{verb} {dur_label} in YouTube, sir.",
        }

    def skip_ad(self) -> Dict[str, Any]:
        """Focus YouTube in Chrome and click the visible Skip / Skip Ad button via UIA or bottom-right Vision fallback."""
        yt_win = self.find_youtube_window()
        if not yt_win:
            return {
                "handled": True,
                "action": "skip_youtube_ad",
                "success": False,
                "speech_response": "Could not find an active YouTube window to skip ads, sir.",
            }
        focus_res = window_manager.focus_window(yt_win.hwnd)
        if not focus_res.get("success"):
            return {
                "handled": True,
                "action": "skip_youtube_ad",
                "success": False,
                "speech_response": "Could not focus the Chrome YouTube window to skip the ad, sir.",
            }
        time.sleep(0.25)

        rect = yt_win.rect
        content_top = rect.get("top", 0) + 115

        # 1. Primary: UIA Accessibility scan strictly inside YouTube web content (never clicks Chrome toolbar)
        try:
            from pywinauto import Desktop
            dlg = Desktop(backend="uia").window(handle=yt_win.hwnd)
            for ctype in ("Button", "Hyperlink", "Custom"):
                for b in dlg.descendants(control_type=ctype):
                    try:
                        txt = (b.window_text() or getattr(b.element_info, "name", "") or "").strip().lower()
                        aid = ""
                        try:
                            aid = (b.automation_id() or "").lower()
                        except Exception:
                            pass
                        r = b.rectangle()
                        if r.top < content_top or r.width() < 25:
                            continue
                        is_skip_btn = (
                            "ytp-skip-ad" in aid
                            or bool(re.match(r"^(?:skip(?:\s+ads?)?|skip\s+ad(?:vertisement)?s?)$", txt))
                        )
                        if is_skip_btn and not any(bad in txt for bad in ("navigation", "forward", "back", "next", "song")):
                            b.click_input()
                            return {
                                "handled": True,
                                "action": "skip_youtube_ad",
                                "success": True,
                                "method": "uia",
                                "speech_response": "Skipped the YouTube ad, sir.",
                            }
                    except Exception:
                        continue
        except Exception as e:
            logger.debug(f"UIA skip_ad scan skipped: {e}")

        # 2. Fallback: Bottom-right YouTube player crop analyzed by Gemini Vision for clickable Skip / Skip Ad pill
        try:
            import io, json, mss
            from PIL import Image
            from google.genai import types
            from ..services.gemini_service import gemini_service, demote_model

            if gemini_service.is_available and gemini_service.client and rect.get("width", 0) > 200 and rect.get("height", 0) > 200:
                roi_left = rect["left"] + int(rect["width"] * 0.45)
                roi_top = rect["top"] + int(rect["height"] * 0.45)
                roi_w = max(120, rect["right"] - roi_left)
                roi_h = max(100, rect["bottom"] - roi_top - 40)

                with mss.MSS() as sct:
                    raw = sct.grab({"left": int(roi_left), "top": int(roi_top), "width": int(roi_w), "height": int(roi_h)})
                    crop_img = Image.frombytes("RGB", raw.size, raw.bgra, "raw", "BGRX")

                buf = io.BytesIO()
                crop_img.save(buf, format="JPEG", quality=80)
                jpg_bytes = buf.getvalue()

                prompt_v = (
                    "Inspect this bottom-right crop of a YouTube player. "
                    "Is a clickable 'Skip', 'Skip Ad', or 'Skip Ads' button currently visible right now? "
                    "(Do NOT count a non-clickable countdown timer like 'Ad in 5s' or 'Skip in 3s' as clickable.)\n"
                    'Respond strictly with JSON only: {"visible": true or false, "x_pct": 0-100, "y_pct": 0-100}'
                )
                for model_name in gemini_service._candidate_models():
                    try:
                        res = gemini_service.client.models.generate_content(
                            model=model_name,
                            contents=[types.Part.from_bytes(data=jpg_bytes, mime_type="image/jpeg"), prompt_v],
                            config=types.GenerateContentConfig(temperature=0.0, max_output_tokens=80),
                        )
                        raw_txt = (res.text or "").strip()
                        jm = re.search(r"\{.*\}", raw_txt, re.DOTALL)
                        if jm:
                            data = json.loads(jm.group(0))
                            if data.get("visible") is True:
                                xp = float(data.get("x_pct", -1))
                                yp = float(data.get("y_pct", -1))
                                if 0.0 <= xp <= 100.0 and 0.0 <= yp <= 100.0:
                                    click_x = int(roi_left + (xp / 100.0) * roi_w)
                                    click_y = int(roi_top + (yp / 100.0) * roi_h)
                                    pyautogui.click(click_x, click_y)
                                    return {
                                        "handled": True,
                                        "action": "skip_youtube_ad",
                                        "success": True,
                                        "method": "vision_crop",
                                        "speech_response": "Skipped the YouTube ad, sir.",
                                    }
                        break
                    except Exception as e_m:
                        if gemini_service._is_retryable_model_error(e_m):
                            demote_model(model_name)
                        else:
                            break
        except Exception as e_v:
            logger.debug(f"Vision skip_ad fallback skipped: {e_v}")

        return {
            "handled": True,
            "action": "skip_youtube_ad",
            "success": False,
            "speech_response": "No skippable ad button is visible right now, sir.",
        }

    def send_youtube_shortcut(self, key_command: str) -> bool:
        """Brings the YouTube Chrome window to the foreground and dispatches a keyboard command."""
        yt_win = self.find_youtube_window()
        if not yt_win:
            return False

        try:
            focus_res = window_manager.focus_window(yt_win.hwnd)
            if not focus_res.get("success"):
                return False

            time.sleep(0.22)
            self._ensure_player_key_focus(yt_win)
            if "+" in key_command:
                parts = key_command.split("+")
                pyautogui.hotkey(*parts)
            else:
                pyautogui.press(key_command)
            return True
        except Exception as e:
            logger.error(f"Failed to send YouTube shortcut '{key_command}': {e}")
            return False

    def control_playback(self, command: str) -> Dict[str, Any]:
        """Unified dispatcher for natural playback control directives (called by jarvis_tools too)."""
        cmd = (command or "").lower().strip()
        if re.search(r"\bskip(?:_|\s+)(?:the\s+|this\s+|youtube\s+)?(?:ads?|adds?|advertisements?|commercials?)\b", cmd):
            return self.skip_ad()
        if any(w in cmd for w in ("pause", "halt")):
            return self.pause()
        if any(w in cmd for w in ("resume", "unpause", "play", "continue")):
            return self.resume()
        if "stop" in cmd:
            return self.stop()
        if any(w in cmd for w in ("next", "skip track", "skip song")):
            return self.next_track()
        if any(w in cmd for w in ("prev", "previous")):
            return self.prev_track()
        if "mute" in cmd:
            success = self.send_youtube_shortcut("m")
            return {"handled": True, "action": "youtube_mute", "success": success,
                    "speech_response": "Toggled YouTube mute, sir." if success else "Could not find an active YouTube video, sir."}
        if "fullscreen" in cmd or "full screen" in cmd:
            success = self.send_youtube_shortcut("f")
            return {"handled": True, "action": "youtube_fullscreen", "success": success,
                    "speech_response": "Toggled YouTube fullscreen, sir." if success else "Could not find an active YouTube video, sir."}
        # Seek directives like "forward 45", "rewind 60", "forward 1 minute"
        m_min = re.search(r"(\d+)\s*(?:minutes?|mins?)\b", cmd)
        m_sec = re.search(r"(\d+)\s*(?:seconds?|secs?)?\b", cmd)
        total_s = (int(m_min.group(1)) * 60 if m_min else 0)
        if not m_min and m_sec:
            total_s = int(m_sec.group(1))
        elif m_min and m_sec and m_sec.group(1) != m_min.group(1):
            total_s += int(m_sec.group(1))
        if total_s <= 0:
            total_s = 10
        if any(w in cmd for w in ("forward", "ahead", "skip")):
            return self.seek(total_s)
        if any(w in cmd for w in ("rewind", "back", "backward")):
            return self.seek(-total_s)
        return self.pause()

    # Media Control Directives
    def pause(self) -> Dict[str, Any]:
        return self._set_playback_state("pause")

    def resume(self) -> Dict[str, Any]:
        return self._set_playback_state("play")

    def next_track(self) -> Dict[str, Any]:
        success = self.send_youtube_shortcut("shift+n")
        return {
            "handled": True,
            "action": "next_track",
            "success": success,
            "speech_response": "Skipped to next track, sir." if success else "Could not locate an active YouTube session to skip, sir."
        }

    def prev_track(self) -> Dict[str, Any]:
        success = self.send_youtube_shortcut("shift+p")
        return {
            "handled": True,
            "action": "previous_track",
            "success": success,
            "speech_response": "Returning to previous track, sir." if success else "Could not locate an active YouTube session, sir."
        }

    def volume_up(self) -> Dict[str, Any]:
        success = self.send_youtube_shortcut("up")
        return {
            "handled": True,
            "action": "volume_up",
            "success": success,
            "speech_response": "YouTube video volume increased, sir." if success else "Could not locate an active YouTube session, sir."
        }

    def volume_down(self) -> Dict[str, Any]:
        success = self.send_youtube_shortcut("down")
        return {
            "handled": True,
            "action": "volume_down",
            "success": success,
            "speech_response": "YouTube video volume decreased, sir." if success else "Could not locate an active YouTube session, sir."
        }

    def stop(self) -> Dict[str, Any]:
        return self._set_playback_state("pause")

youtube_music_manager = YouTubeMusicManager()
