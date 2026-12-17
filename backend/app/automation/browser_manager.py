"""
JARVIS Universal Browser Manager
Supports all installed Windows browsers: Google Chrome (default), Microsoft Edge, Firefox, Brave, and Opera.
Implements dynamic profile discovery, strict user account selection, and Playwright web automation.
"""

from . import desktop_init
import os
import sys
import time
import json
import subprocess
import urllib.parse
from typing import List, Dict, Optional, Any
from dataclasses import dataclass, asdict
import psutil
from playwright.sync_api import sync_playwright, Browser, BrowserContext, Page
from .window_manager import window_manager

@dataclass
class BrowserProfile:
    browser: str
    folder: str
    name: str
    email: str
    is_default: bool = False

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)

@dataclass
class BrowserInfo:
    id: str
    name: str
    channel: str  # chrome | msedge | firefox | chromium
    executable_path: str
    installed: bool
    profiles: List[BrowserProfile]

    def to_dict(self) -> Dict[str, Any]:
        d = asdict(self)
        d["profiles"] = [p.to_dict() for p in self.profiles]
        return d

class BrowserManager:
    def __init__(self):
        self._browsers: Dict[str, BrowserInfo] = {}
        self._active_playwright = None
        self._playwright_instance = None
        self._active_browser_obj: Optional[Browser] = None
        self._active_context: Optional[BrowserContext] = None
        self._active_page: Optional[Page] = None
        self._selected_profile: Optional[BrowserProfile] = None

    def detect_browsers(self, force_refresh: bool = False) -> Dict[str, BrowserInfo]:
        if self._browsers and not force_refresh:
            return self._browsers

        self._browsers.clear()

        # 1. Google Chrome (Default)
        chrome_exe = os.path.expandvars(r"%ProgramFiles%\Google\Chrome\Application\chrome.exe")
        if not os.path.exists(chrome_exe):
            chrome_exe = os.path.expandvars(r"%ProgramFiles(x86)%\Google\Chrome\Application\chrome.exe")
        if not os.path.exists(chrome_exe):
            chrome_exe = os.path.expandvars(r"%LocalAppData%\Google\Chrome\Application\chrome.exe")

        chrome_installed = os.path.exists(chrome_exe)
        chrome_profiles = self._scan_chromium_profiles(
            "chrome", os.path.expandvars(r"%LOCALAPPDATA%\Google\Chrome\User Data")
        )
        self._browsers["chrome"] = BrowserInfo(
            id="chrome",
            name="Google Chrome (Default)",
            channel="chrome",
            executable_path=chrome_exe if chrome_installed else "",
            installed=chrome_installed,
            profiles=chrome_profiles,
        )

        # 2. Microsoft Edge
        edge_exe = os.path.expandvars(r"%ProgramFiles(x86)%\Microsoft\Edge\Application\msedge.exe")
        if not os.path.exists(edge_exe):
            edge_exe = os.path.expandvars(r"%ProgramFiles%\Microsoft\Edge\Application\msedge.exe")

        edge_installed = os.path.exists(edge_exe)
        edge_profiles = self._scan_chromium_profiles(
            "edge", os.path.expandvars(r"%LOCALAPPDATA%\Microsoft\Edge\User Data")
        )
        self._browsers["edge"] = BrowserInfo(
            id="edge",
            name="Microsoft Edge",
            channel="msedge",
            executable_path=edge_exe if edge_installed else "",
            installed=edge_installed,
            profiles=edge_profiles,
        )

        # 3. Brave Browser
        brave_exe = os.path.expandvars(r"%ProgramFiles%\BraveSoftware\Brave-Browser\Application\brave.exe")
        brave_installed = os.path.exists(brave_exe)
        brave_profiles = self._scan_chromium_profiles(
            "brave", os.path.expandvars(r"%LOCALAPPDATA%\BraveSoftware\Brave-Browser\User Data")
        )
        self._browsers["brave"] = BrowserInfo(
            id="brave",
            name="Brave Browser",
            channel="chrome",
            executable_path=brave_exe if brave_installed else "",
            installed=brave_installed,
            profiles=brave_profiles,
        )

        # 4. Mozilla Firefox
        firefox_exe = os.path.expandvars(r"%ProgramFiles%\Mozilla Firefox\firefox.exe")
        if not os.path.exists(firefox_exe):
            firefox_exe = os.path.expandvars(r"%ProgramFiles(x86)%\Mozilla Firefox\firefox.exe")
        firefox_installed = os.path.exists(firefox_exe)
        firefox_profiles = self._scan_firefox_profiles()
        self._browsers["firefox"] = BrowserInfo(
            id="firefox",
            name="Mozilla Firefox",
            channel="firefox",
            executable_path=firefox_exe if firefox_installed else "",
            installed=firefox_installed,
            profiles=firefox_profiles,
        )

        return self._browsers

    def _scan_chromium_profiles(self, browser_name: str, user_data_dir: str) -> List[BrowserProfile]:
        local_state_path = os.path.join(user_data_dir, "Local State")
        profiles: List[BrowserProfile] = []

        if os.path.exists(local_state_path):
            try:
                with open(local_state_path, "r", encoding="utf-8") as f:
                    data = json.load(f)
                    info_cache = data.get("profile", {}).get("info_cache", {})
                    for folder, meta in info_cache.items():
                        name = meta.get("name", folder)
                        email = meta.get("user_name", "")
                        profiles.append(BrowserProfile(
                            browser=browser_name,
                            folder=folder,
                            name=name,
                            email=email,
                            is_default=(folder == "Default"),
                        ))
            except Exception:
                pass

        if not profiles and os.path.isdir(user_data_dir):
            profiles.append(BrowserProfile(
                browser=browser_name,
                folder="Default",
                name="Default User",
                email="",
                is_default=True,
            ))

        return profiles

    def _scan_firefox_profiles(self) -> List[BrowserProfile]:
        profiles: List[BrowserProfile] = []
        ini_path = os.path.expandvars(r"%APPDATA%\Mozilla\Firefox\profiles.ini")
        if os.path.exists(ini_path):
            try:
                import configparser
                config = configparser.ConfigParser()
                config.read(ini_path)
                for section in config.sections():
                    if section.startswith("Profile"):
                        name = config.get(section, "Name", fallback="Default")
                        path = config.get(section, "Path", fallback="")
                        is_def = config.get(section, "Default", fallback="0") == "1"
                        profiles.append(BrowserProfile(
                            browser="firefox",
                            folder=path,
                            name=name,
                            email="",
                            is_default=is_def,
                        ))
            except Exception:
                pass
        return profiles

    def get_profiles(self, browser: str = "chrome") -> List[BrowserProfile]:
        browsers = self.detect_browsers()
        b_info = browsers.get(browser.lower())
        if not b_info or not b_info.installed:
            return []
        return b_info.profiles

    def open_browser_window(
        self,
        url: Optional[str] = None,
        browser: str = "chrome",
        profile_query: Optional[str] = None,
    ) -> Dict[str, Any]:
        """
        Launches the browser on the Windows desktop.
        Enforces user profile selection whenever multiple profiles exist.
        """
        from ..security.gateway import security_gateway
        if security_gateway.is_emergency_stopped():
            return {"success": False, "blocked": True, "error": "Blocked: Emergency Stop is active."}
        if url:
            from ..security.ssrf import check_ssrf
            ssrf_err = check_ssrf(url)
            if ssrf_err:
                return {"success": False, "blocked": True, "error": f"Blocked by SSRF policy: {ssrf_err}"}

        browsers = self.detect_browsers()
        b_info = browsers.get(browser.lower(), browsers.get("chrome"))

        if not b_info or not b_info.installed:
            return {
                "success": False,
                "error": f"Browser '{browser}' is not installed on this system."
            }

        # Check profile selection
        profiles = b_info.profiles
        target_profile = None

        if len(profiles) > 1:
            if not profile_query:
                # Return profile choices for user selection
                profile_list = [
                    f"{idx + 1}. {p.name}" + (f" ({p.email})" if p.email else "")
                    for idx, p in enumerate(profiles)
                ]
                return {
                    "success": False,
                    "status": "AWAITING_PROFILE_SELECTION",
                    "browser": b_info.name,
                    "profiles": [p.to_dict() for p in profiles],
                    "message": (
                        f"Multiple profiles detected for {b_info.name}. "
                        f"Please select which profile you would like JARVIS to open:\n" +
                        "\n".join(profile_list)
                    )
                }

            # Match user selected profile
            pq = profile_query.lower().strip()
            # Check by index (e.g. "1" or "2")
            if pq.isdigit() and 1 <= int(pq) <= len(profiles):
                target_profile = profiles[int(pq) - 1]
            else:
                for p in profiles:
                    if pq in p.name.lower() or (p.email and pq in p.email.lower()) or pq == p.folder.lower():
                        target_profile = p
                        break

            if not target_profile:
                return {
                    "success": False,
                    "error": f"Could not find profile matching '{profile_query}'. Available: {', '.join([p.name for p in profiles])}"
                }
        elif len(profiles) == 1:
            target_profile = profiles[0]

        self._selected_profile = target_profile
        folder_flag = f"--profile-directory={target_profile.folder}" if target_profile else ""
        target_url = url or "https://www.google.com"

        cmd = [b_info.executable_path]
        if folder_flag:
            cmd.append(folder_flag)
        cmd.append("--new-window")
        cmd.append(target_url)

        try:
            creationflags = subprocess.CREATE_NEW_PROCESS_GROUP if sys.platform == "win32" else 0
            subprocess.Popen(cmd, creationflags=creationflags)
            # Multi-attempt verification (up to 5.0 seconds)
            verified = False
            for _ in range(12):
                time.sleep(0.35)
                # Check active windows
                try:
                    for w in window_manager.list_windows():
                        if b_info.id in w.process_name.lower():
                            verified = True
                            window_manager.focus_window(w.hwnd)
                            break
                except Exception:
                    pass
                if verified:
                    break

                # Check process table
                for p in psutil.process_iter(["name"]):
                    try:
                        pname = (p.info.get("name") or "").lower()
                        if b_info.id in pname:
                            verified = True
                            break
                    except Exception:
                        pass
                if verified:
                    break

            if not verified:
                return {
                    "success": False,
                    "verified": False,
                    "error": f"{b_info.name} process or window failed to initialize within the timeout period."
                }

            return {
                "success": True,
                "verified": True,
                "browser": b_info.name,
                "profile": target_profile.to_dict() if target_profile else None,
                "url": url or "about:blank",
                "message": f"Successfully launched {b_info.name} with profile '{target_profile.name if target_profile else 'Default'}'. Sessions and cookies preserved."
            }
        except Exception as e:
            return {"success": False, "error": f"Failed to launch {b_info.name}: {str(e)}"}

    def _ensure_playwright(self, browser: str = "chrome"):
        if not self._playwright_instance:
            self._active_playwright = sync_playwright()
            self._playwright_instance = self._active_playwright.start()

        if not self._active_browser_obj or not self._active_browser_obj.is_connected():
            b_channel = "chrome" if browser.lower() == "chrome" else "msedge" if browser.lower() == "edge" else None
            try:
                self._active_browser_obj = self._playwright_instance.chromium.launch(
                    channel=b_channel,
                    headless=False
                )
            except Exception:
                self._active_browser_obj = self._playwright_instance.chromium.launch(headless=False)

            self._active_context = self._active_browser_obj.new_context(
                viewport={"width": 1280, "height": 800}
            )
            self._active_page = self._active_context.new_page()

    def navigate(self, url: str, browser: str = "chrome") -> Dict[str, Any]:
        """Navigates to URL and returns page title and accessible summary."""
        from ..security.gateway import security_gateway
        from ..security.ssrf import check_ssrf
        if security_gateway.is_emergency_stopped():
            return {"success": False, "blocked": True, "error": "Blocked: Emergency Stop is active."}
        try:
            target_url = (url or "").strip()
            if target_url and not target_url.startswith(("http://", "https://")) and "://" not in target_url and target_url.lower() != "about:blank":
                target_url = "https://" + target_url
            ssrf_err = check_ssrf(target_url)
            if ssrf_err:
                return {"success": False, "blocked": True, "error": f"Blocked by SSRF policy: {ssrf_err}"}

            self._ensure_playwright(browser)
            self._active_page.goto(target_url, wait_until="domcontentloaded", timeout=30000)
            title = self._active_page.title()
            current_url = self._active_page.url

            return {
                "success": True,
                "title": title,
                "url": current_url,
                "message": f"Navigated to '{title}' ({current_url})."
            }
        except Exception as e:
            return {"success": False, "error": f"Navigation failed: {str(e)}"}

    def search_web(self, query: str, search_engine: str = "duckduckgo", browser: str = "chrome") -> Dict[str, Any]:
        """Searches the web and retrieves organic results summary."""
        encoded = urllib.parse.quote(query)
        if search_engine.lower() == "bing":
            url = f"https://www.bing.com/search?q={encoded}"
        elif search_engine.lower() == "google":
            url = f"https://www.google.com/search?q={encoded}"
        else:
            url = f"https://duckduckgo.com/?q={encoded}"

        nav_res = self.navigate(url, browser=browser)
        if not nav_res["success"]:
            return nav_res

        # Extract accessible headlines / search result snippets
        try:
            results = []
            headers = self._active_page.query_selector_all("h3")
            for h in headers[:8]:
                txt = h.inner_text().strip()
                if txt and len(txt) > 3:
                    results.append(txt)

            return {
                "success": True,
                "query": query,
                "url": nav_res["url"],
                "results_count": len(results),
                "top_results": results,
                "message": f"Retrieved {len(results)} search results for '{query}'."
            }
        except Exception:
            return nav_res

    def get_page_text(self) -> Dict[str, Any]:
        """Extracts accessible text content from the current active webpage."""
        if not self._active_page:
            return {"success": False, "error": "No browser page is currently active."}

        try:
            title = self._active_page.title()
            body_text = self._active_page.inner_text("body")
            # Compact whitespace
            lines = [line.strip() for line in body_text.splitlines() if line.strip()]
            compact_text = "\n".join(lines[:120])[:3000]  # First 120 key lines
            from ..security.injection_scanner import injection_scanner
            scan = injection_scanner.wrap_untrusted("web_page", compact_text)

            return {
                "success": True,
                "title": title,
                "url": self._active_page.url,
                "content_preview": compact_text,
                "untrusted_wrapped": scan["wrapped_text"],
                "injection_detected": not scan["clean"],
                "security_scan": scan,
            }
        except Exception as e:
            return {"success": False, "error": f"Failed to extract text: {str(e)}"}

    def click_element(self, selector_or_text: str) -> Dict[str, Any]:
        if not self._active_page:
            return {"success": False, "error": "No browser page is currently active."}

        try:
            # Try by selector first, then by text
            if self._active_page.locator(selector_or_text).count() > 0:
                self._active_page.locator(selector_or_text).first.click(timeout=5000)
            else:
                self._active_page.get_by_text(selector_or_text).first.click(timeout=5000)

            return {
                "success": True,
                "message": f"Successfully clicked element '{selector_or_text}' on page."
            }
        except Exception as e:
            return {"success": False, "error": f"Click element '{selector_or_text}' failed: {str(e)}"}

    def type_text(self, selector: str, text: str) -> Dict[str, Any]:
        if not self._active_page:
            return {"success": False, "error": "No browser page is currently active."}

        try:
            self._active_page.fill(selector, text, timeout=5000)
            return {"success": True, "message": f"Successfully typed text into '{selector}'."}
        except Exception as e:
            return {"success": False, "error": f"Type text into '{selector}' failed: {str(e)}"}

    def scroll_page(self, direction: str = "down", amount: int = 600) -> Dict[str, Any]:
        if not self._active_page:
            return {"success": False, "error": "No browser page is active."}

        try:
            delta = amount if direction.lower() == "down" else -amount
            self._active_page.evaluate(f"window.scrollBy(0, {delta})")
            return {"success": True, "scrolled": direction, "amount": amount}
        except Exception as e:
            return {"success": False, "error": f"Scroll failed: {str(e)}"}

    def take_screenshot(self) -> Dict[str, Any]:
        if not self._active_page:
            return {"success": False, "error": "No browser page is active."}

        try:
            import base64
            png_bytes = self._active_page.screenshot(full_page=False)
            b64_str = base64.b64encode(png_bytes).decode("utf-8")
            return {
                "success": True,
                "title": self._active_page.title(),
                "url": self._active_page.url,
                "size_bytes": len(png_bytes),
                "base64": b64_str,
                "message": f"Captured screenshot of active page: '{self._active_page.title()}'."
            }
        except Exception as e:
            return {"success": False, "error": f"Webpage screenshot failed: {str(e)}"}

    def close(self):
        try:
            if self._active_browser_obj:
                self._active_browser_obj.close()
            if self._active_playwright:
                self._active_playwright.stop()
        except Exception:
            pass
        self._active_browser_obj = None
        self._active_context = None
        self._active_page = None
        self._active_playwright = None
        self._playwright_instance = None

browser_manager = BrowserManager()
try:
    from ..security.gateway import security_gateway as _sec_gw
    _sec_gw.register_cancel_hook("playwright_browser", browser_manager.close)
except Exception:
    pass
