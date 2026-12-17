"""
JARVIS Iron Man Natural Language Function/Tool Calling Engine
Translates natural, casual, conversational, or imperfect English directives
into strictly verified Python desktop, browser, messaging, email, Notepad,
brightness, media, vision, and assistant actions via native Gemini `types.Tool`
with Groq OpenAI-format tool-calling failover.
"""

import os
import re
import json
import asyncio
import logging
from typing import Dict, Any, List, Optional

logger = logging.getLogger("jarvis.tools")

# Unified JSON Schema definitions shared cleanly across Gemini FunctionDeclaration & Groq OpenAI tools
TOOL_SPECS: List[Dict[str, Any]] = [
    {
        "name": "set_screen_brightness",
        "description": "Set the Windows PC monitor/laptop screen brightness to an exact percentage (0-100). Use whenever user asks to set, raise, lower, or change screen brightness to a specific number.",
        "parameters": {
            "type": "object",
            "properties": {
                "level": {"type": "integer", "description": "Target brightness percentage from 0 to 100."}
            },
            "required": ["level"],
        },
    },
    {
        "name": "adjust_screen_brightness",
        "description": "Increase or decrease current Windows screen brightness relatively when user does not give an exact number (e.g. 'make screen brighter', 'dim display a bit').",
        "parameters": {
            "type": "object",
            "properties": {
                "delta": {"type": "integer", "description": "Relative percentage delta, positive to brighten (e.g. 20) or negative to dim (e.g. -20)."}
            },
            "required": ["delta"],
        },
    },
    {
        "name": "get_screen_brightness",
        "description": "Read and report the current Windows monitor/laptop screen brightness percentage.",
        "parameters": {"type": "object", "properties": {}, "required": []},
    },
    {
        "name": "set_speaker_volume",
        "description": "Set the Windows PC master speaker volume to an exact percentage (0-100). Use whenever user asks to set, raise, lower, or change speaker/system volume to a specific number or from X to Y.",
        "parameters": {
            "type": "object",
            "properties": {
                "level": {"type": "integer", "description": "Target speaker volume percentage from 0 to 100."}
            },
            "required": ["level"],
        },
    },
    {
        "name": "adjust_speaker_volume",
        "description": "Increase or decrease current Windows master speaker volume relatively when user does not give an exact target percentage.",
        "parameters": {
            "type": "object",
            "properties": {
                "delta": {"type": "integer", "description": "Relative percentage delta, e.g. 15 or -15."}
            },
            "required": ["delta"],
        },
    },
    {
        "name": "get_speaker_volume",
        "description": "Read and report the current Windows PC master speaker volume percentage and mute state.",
        "parameters": {"type": "object", "properties": {}, "required": []},
    },
    {
        "name": "mute_speaker_volume",
        "description": "Mute or unmute Windows master speakers.",
        "parameters": {
            "type": "object",
            "properties": {
                "muted": {"type": "boolean", "description": "True to mute, False to unmute."}
            },
            "required": ["muted"],
        },
    },
    {
        "name": "open_app_or_website",
        "description": "Open ANY installed Windows desktop application (VS Code, Settings, Store, Spotify, Paint, Blender, Calculator, etc.), open ANY website (YouTube, GitHub, Instagram, custom domains), open Chrome with a profile, or search inside an opened app.",
        "parameters": {
            "type": "object",
            "properties": {
                "target": {"type": "string", "description": "App name, website name/URL, or Chrome target."},
                "chrome_profile": {"type": "string", "description": "Optional Chrome profile name/email/number if specified."},
                "search_query": {"type": "string", "description": "Optional in-app search query if user asked to search inside the app."},
            },
            "required": ["target"],
        },
    },
    {
        "name": "close_application",
        "description": "Close ANY currently open desktop application, file, folder, or browser file tab by name, title, filename, or contextual reference ('it', 'that', 'the file', 'the app').",
        "parameters": {
            "type": "object",
            "properties": {
                "target": {"type": "string", "description": "Application/window/filename to close, or 'it'/'the file'/'the app' for the most recently opened item."}
            },
            "required": ["target"],
        },
    },
    {
        "name": "whatsapp_action",
        "description": (
            "Control WhatsApp Desktop: open WhatsApp, open a contact chat, prepare/send a message, "
            "type in the currently open chat, clear/remove already-typed draft text in the input box, "
            "place a voice or video call ('call', 'ring', 'dial', 'video call'), check unread messages, "
            "list unread senders, or read a contact's messages aloud."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "enum": [
                        "open", "open_chat", "send_message", "type_message",
                        "clear_typed", "call", "check_unread", "unread_senders",
                        "read_messages", "close",
                    ],
                    "description": "WhatsApp operation to execute.",
                },
                "contact": {"type": "string", "description": "Contact name or phone number when applicable."},
                "message": {"type": "string", "description": "Exact message text to type or send."},
                "send_now": {"type": "boolean", "description": "True if user wants the message sent immediately without confirmation."},
                "call_type": {"type": "string", "enum": ["voice", "video"], "description": "Call mode when action='call'."},
            },
            "required": ["action"],
        },
    },
    {
        "name": "notepad_action",
        "description": (
            "Control Windows Notepad: write dictated text, generate complete code/answers inside Notepad, "
            "write/paste the PREVIOUSLY generated code or response from conversation history into Notepad "
            "('in notepad', 'put that in notepad', 'write this in notepad' -> action='write_previous'), "
            "move cursor to the next line (optionally typing text on the new line), remove specific text, "
            "delete a line range (start_line..end_line), delete first/last lines, clear all Notepad text, or save."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "enum": [
                        "open", "write_or_code", "write_previous", "next_line", "delete_lines",
                        "delete_first_lines", "delete_last_lines", "delete_text", "clear", "save",
                    ],
                },
                "text_or_prompt": {"type": "string", "description": "Exact text/code to insert, code prompt, text to remove, or filename for save."},
                "start_line": {"type": "integer", "description": "1-based start line number for line deletion."},
                "end_line": {"type": "integer", "description": "1-based end line number for line deletion."},
                "line_count": {"type": "integer", "description": "Line count for delete_first_lines / delete_last_lines."},
            },
            "required": ["action"],
        },
    },
    {
        "name": "gmail_action",
        "description": (
            "Interact with the user's connected Gmail inbox: fetch latest/unread emails list ('list_latest'), "
            "open Gmail inbox ('open_inbox'), open a direct thread ID ('open_thread'), or read a specific "
            "email's full body by sender, subject, or ordinal ('first', 'second', 'third', 'latest', 'silexa ai', etc.) "
            "using action='open_and_read' (and set open_in_chrome=True if user also asked to open it)."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "enum": ["list_latest", "open_inbox", "open_and_read", "open_thread"],
                },
                "query": {"type": "string", "description": "Sender/subject keyword (e.g. 'Zomato', 'Silexa AI', 'Flipkart', 'first', '2nd', 'latest') or thread ID."},
                "unread_only": {"type": "boolean", "description": "True only if user specifically asked for unread-only emails."},
                "open_in_chrome": {"type": "boolean", "description": "True when user asked to open/show the email in Chrome."},
            },
            "required": ["action"],
        },
    },
    {
        "name": "inspect_camera",
        "description": "Look through the live webcam right now to see the user, surroundings, held objects, wrappers, bottles, labels, logos, or brand names.",
        "parameters": {
            "type": "object",
            "properties": {
                "question": {"type": "string", "description": "What to identify or check in the live webcam image."}
            },
            "required": ["question"],
        },
    },
    {
        "name": "inspect_screen",
        "description": "Capture a fresh screenshot of the Windows desktop right now to inspect what app, browser video, code, error, terminal command, or window is visible on screen.",
        "parameters": {
            "type": "object",
            "properties": {
                "question": {"type": "string", "description": "What to examine or explain on the user's screen."}
            },
            "required": ["question"],
        },
    },
    {
        "name": "play_or_control_youtube",
        "description": "Play music/videos on YouTube or control active YouTube playback (pause, play, resume, next, previous, mute, fullscreen, skip ad / advertisement, or skip forward/back by exact seconds or minutes like 'forward 45 seconds', 'rewind 1 minute').",
        "parameters": {
            "type": "object",
            "properties": {
                "song_or_query": {"type": "string", "description": "Song or video name to play on YouTube."},
                "control_action": {"type": "string", "description": "Playback control command such as 'pause', 'play', 'next', 'mute', 'skip ad', 'forward 45 seconds', 'rewind 1 minute'."},
                "chrome_profile": {"type": "string", "description": "Optional Chrome profile name."},
            },
            "required": [],
        },
    },
    {
        "name": "lock_windows_screen",
        "description": "Lock the Windows laptop/PC lock screen immediately (when user says 'lock my laptop', 'lock screen', 'lock my PC', 'lock system').",
        "parameters": {"type": "object", "properties": {}, "required": []},
    },
    {
        "name": "calculate_or_weather_or_time",
        "description": "Evaluate mathematical expressions, compute in Windows Calculator, or query live current time or weather.",
        "parameters": {
            "type": "object",
            "properties": {
                "kind": {"type": "string", "enum": ["math", "calculator", "weather", "time"]},
                "query": {"type": "string", "description": "Math expression, city/location for weather/time, or empty for local time."},
            },
            "required": ["kind", "query"],
        },
    },
    {
        "name": "memory_or_files_or_assistant",
        "description": "Store/recall/forget personal memories, find/open/summarize local files, or manage tasks/reminders/notes. Do NOT call for pure Q&A about an indexed spec/document (let chat answer directly using RAG context).",
        "parameters": {
            "type": "object",
            "properties": {
                "directive": {"type": "string", "description": "Clean natural action phrase describing the memory, file search, task, reminder, or note action."}
            },
            "required": ["directive"],
        },
    },
    {
        "name": "autonomous_browser_task",
        "description": (
            "Navigate and perform multi-step interactive workflows on ANY website (clicking buttons/links/menus, "
            "filling forms, managing tabs, scrolling, downloading approved files) using Playwright accessibility & DOM inspection."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "goal": {"type": "string", "description": "Clear goal for the autonomous browser agent."},
                "start_url": {"type": "string", "description": "Optional starting URL if known."},
                "chrome_profile": {"type": "string", "description": "Optional Chrome profile name if specified."},
            },
            "required": ["goal"],
        },
    },
    {
        "name": "autonomous_desktop_task",
        "description": (
            "Perform general-purpose multi-step Windows desktop control across unfamiliar applications using "
            "Microsoft UI Automation (UIA), RapidOCR screen localization, menus, mouse drag/click, and keyboard shortcuts."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "goal": {"type": "string", "description": "Desktop task or multi-step UI workflow to carry out cleanly."},
            },
            "required": ["goal"],
        },
    },
    {
        "name": "offline_analyze_file",
        "description": "Read and summarize or answer questions about an approved local file/document offline without cloud calls.",
        "parameters": {
            "type": "object",
            "properties": {
                "file_path": {"type": "string", "description": "Path or filename to analyze."},
                "question": {"type": "string", "description": "Optional specific question about the file."},
            },
            "required": ["file_path"],
        },
    },
]

TOOL_ROUTER_SYSTEM_PROMPT = (
    "You are J.A.R.V.I.S.'s native execution planner on Windows 11. "
    "Understand casual, conversational, follow-up, shorthand, or imperfect English seamlessly like Iron Man's JARVIS.\n"
    "RULES:\n"
    "1. Whenever the user implies ANY computer, messaging, calling, email, Notepad, brightness, volume, close app/file, web, YouTube, file, memory, task, webcam, or screen inspection action, call the best matching tool immediately.\n"
    "2. If user says a follow-up like 'in notepad', 'write that in notepad', 'put this in notepad', or 'paste it in notepad' right after you provided code or text, IMMEDIATELY call `notepad_action(action='write_previous')`.\n"
    "3. If user asks to read/open a specific email (by sender, subject, or ordinal like 'read silexa ai mail', 'read the first email', 'open Zomato email'), ALWAYS call `gmail_action(action='open_and_read', query=...)` instead of `list_latest`.\n"
    "4. If user says 'close it', 'close that', 'close the file', or 'close <app/file>', call `close_application(target=...)`.\n"
    "5. Never invent parameters that weren't implied; map conversational fillers cleanly.\n"
    "6. When user asks for multi-step or unfamiliar website navigation, clicking links/buttons/menus, filling forms, managing tabs, or downloading/uploading files, call `autonomous_browser_task`.\n"
    "7. When user asks to interact with unfamiliar Windows desktop apps, menus, OCR text, screen clicks/drags, or multi-step UI workflows, call `autonomous_desktop_task`.\n"
    "8. When external MCP tools (`mcp__*`) or reusable skills (`skill__*`) are declared and relevant to the user's request, call them accurately using their declared parameters.\n"
    "9. Only skip calling a tool when the user is purely chatting OR asking a general/indexed-document knowledge question (no PC/desktop/browser/email/WhatsApp/vision/MCP/skill execution needed)."
)


def _resolve_gateway_policy(fn_name: str, args: Dict[str, Any], raw_prompt: str) -> tuple[str, Dict[str, Any]]:
    """Map LLM tool calls strictly to canonical SecurityGateway action types & inspectable params."""
    a = dict(args or {})
    a.setdefault("raw_prompt", raw_prompt)

    if fn_name in ("set_screen_brightness", "adjust_screen_brightness", "get_screen_brightness"):
        return "brightness_control", a
    if fn_name in ("set_speaker_volume", "adjust_speaker_volume", "get_speaker_volume", "mute_speaker_volume"):
        return "volume_control", a
    if fn_name == "open_app_or_website":
        target = str(a.get("target") or "").strip()
        if any(dom in target.lower() for dom in ("http://", "https://", ".com", ".org", ".net", ".io")):
            return "browser_open", {"url": target, **a}
        return "launch_app", {"app": target, **a}
    if fn_name == "close_application":
        return "close_window", {"target": a.get("target", "it"), **a}
    if fn_name == "whatsapp_action":
        act = str(a.get("action") or "").lower()
        ct = str(a.get("call_type") or "voice").lower()
        if act == "call":
            return ("whatsapp_video_call" if ct == "video" else "whatsapp_call"), a
        if act in ("send_message", "type_message") and bool(a.get("send_now", act == "send_message")):
            return "whatsapp_send", {"contact": a.get("contact") or "current_chat", "message": a.get("message") or ""}
        mapping = {
            "open": "open_whatsapp",
            "close": "close_whatsapp",
            "clear_typed": "whatsapp_clear_draft",
            "check_unread": "whatsapp_check_unread",
            "unread_senders": "whatsapp_check_unread",
            "read_messages": "whatsapp_read_unread",
            "open_chat": "whatsapp_open_chat",
            "type_message": "whatsapp_prepare_message",
        }
        return mapping.get(act, "whatsapp_open_chat"), a
    if fn_name == "notepad_action":
        act = str(a.get("action") or "").lower()
        if act == "clear":
            return "notepad_clear", a
        if act in ("delete_lines", "delete_first_lines", "delete_last_lines", "delete_text"):
            return "notepad_delete", a
        if act == "save":
            return "notepad_save", {"filename": a.get("text_or_prompt", ""), **a}
        if act == "next_line":
            return "notepad_newline", a
        if act == "open":
            return "notepad_open", a
        return "notepad_write", {"text": a.get("text_or_prompt", ""), **a}
    if fn_name == "gmail_action":
        act = str(a.get("action") or "").lower()
        if act == "list_latest":
            return "gmail_list", a
        if act in ("open_inbox", "open_thread"):
            return "gmail_open", a
        return "gmail_read", a
    if fn_name == "inspect_camera":
        return "camera_capture", a
    if fn_name == "inspect_screen":
        return "screen_vision", a
    if fn_name == "play_or_control_youtube":
        if a.get("song_or_query"):
            return "play_music", a
        if "skip" in str(a.get("control_action", "")).lower():
            return "youtube_skip_ad", a
        return "youtube_control", a
    if fn_name == "lock_windows_screen":
        return "system_lock", a
    if fn_name == "calculate_or_weather_or_time":
        k = str(a.get("kind") or "math").lower()
        return {"calculator": "calculator_compute", "weather": "weather", "time": "current_time"}.get(k, "math_evaluate"), a
    if fn_name == "memory_or_files_or_assistant":
        d = str(a.get("directive") or raw_prompt).lower()
        if any(w in d for w in ("forget", "delete memory", "remove memory")):
            return "memory_forget", {"key": a.get("directive", raw_prompt), **a}
        if "open" in d and any(w in d for w in ("file", "folder", "document", ".")):
            return "file_open", {"text": a.get("directive", raw_prompt)}
        if any(w in d for w in ("find", "search", "locate")):
            return "file_find", a
        return "daily_summary", a
    if fn_name == "autonomous_browser_task":
        return "autonomous_browser_run", a
    if fn_name == "autonomous_desktop_task":
        return "autonomous_desktop_run", a
    if fn_name == "offline_analyze_file":
        return "offline_file_analyze", a
    return fn_name, a


def _execute_tool(
    fn_name: str,
    args: Dict[str, Any],
    raw_prompt: str,
    camera_frame_b64: Optional[str] = None,
    history: Optional[List[Dict[str, str]]] = None,
) -> Optional[Dict[str, Any]]:
    """Fail-closed SecurityGateway wrapper around all verified Python LLM tools."""
    from ..security.gateway import security_gateway

    if fn_name.startswith("mcp__"):
        from ..phase7.mcp_client import mcp_manager
        return mcp_manager.call_tool(fn_name, args, source="ai_tool_calling")

    if fn_name.startswith("skill__"):
        from ..phase7.skills import skill_manager
        skill_name = fn_name[len("skill__") :]
        return skill_manager.run_skill(skill_name, args, source="ai_tool_calling")

    action_type, policy_params = _resolve_gateway_policy(fn_name, args, raw_prompt)
    return security_gateway.execute_guarded(
        action_type,
        policy_params,
        lambda: _execute_tool_impl(fn_name, args, raw_prompt, camera_frame_b64, history),
        source="ai_tool_calling",
    )


def _execute_tool_impl(
    fn_name: str,
    args: Dict[str, Any],
    raw_prompt: str,
    camera_frame_b64: Optional[str] = None,
    history: Optional[List[Dict[str, str]]] = None,
) -> Optional[Dict[str, Any]]:
    """Executes one resolved tool strictly against real verified Python modules."""
    from .intent_dispatcher import intent_dispatcher
    from .brightness_control import brightness_controller
    from .volume_control import volume_controller
    from .whatsapp_automation import whatsapp_automation
    from .gmail_service import gmail_service
    from .camera_vision import camera_vision
    from .pending_actions import pending_action_manager
    from .browser_manager import browser_manager
    from .window_manager import window_manager
    from .youtube_music import youtube_music_manager
    from .calculator_automation import calculator_automation
    from .math_engine import math_engine
    from .weather_service import weather_service
    from ..phase4.screen.screen_service import screen_service
    from ..phase4.intent_handler import phase4_intent_handler

    logger.info(f"[JARVIS_TOOLS] Executing tool '{fn_name}' args={args}")

    if fn_name == "set_screen_brightness":
        raw_lvl = int(args.get("level", 50))
        if raw_lvl < 0 or raw_lvl > 100:
            return {
                "handled": True,
                "action": "set_brightness",
                "success": False,
                "speech_response": f"Brightness must be between 0 and 100 percent, sir ({raw_lvl}% is out of range).",
            }
        return brightness_controller.set_brightness(raw_lvl)

    if fn_name == "adjust_screen_brightness":
        return brightness_controller.adjust_brightness(int(args.get("delta", 20)))

    if fn_name == "get_screen_brightness":
        cur = brightness_controller.get_brightness()
        if cur is None:
            return {"handled": True, "action": "get_brightness", "success": False,
                    "speech_response": "I could not read your current monitor brightness level, sir."}
        return {"handled": True, "action": "get_brightness", "success": True, "level": cur,
                "speech_response": f"Your screen brightness is currently at {cur} percent, sir."}

    if fn_name == "set_speaker_volume":
        return volume_controller.set_volume(int(args.get("level", 50)))

    if fn_name == "adjust_speaker_volume":
        return volume_controller.adjust_volume(int(args.get("delta", 10)))

    if fn_name == "get_speaker_volume":
        cur = volume_controller.get_volume()
        muted = volume_controller.is_muted()
        if cur is None:
            return {"handled": True, "action": "get_volume", "success": False,
                    "speech_response": "I could not read your current Windows speaker volume, sir."}
        mute_note = " (currently muted)" if muted else ""
        return {"handled": True, "action": "get_volume", "success": True, "level": cur, "muted": muted,
                "speech_response": f"Your speaker volume is currently at {cur} percent{mute_note}, sir."}

    if fn_name == "mute_speaker_volume":
        return volume_controller.set_mute(bool(args.get("muted", True)))

    if fn_name == "open_app_or_website":
        target = str(args.get("target") or "").strip()
        prof = str(args.get("chrome_profile") or "").strip()
        sq = str(args.get("search_query") or "").strip()
        if sq:
            return intent_dispatcher._perform_in_app_search(target, sq)
        phrase = f"open {target}" + (f" in {prof} profile" if prof else "")
        return intent_dispatcher.try_dispatch(phrase, camera_frame_b64=camera_frame_b64, history=history)

    if fn_name == "close_application":
        target = str(args.get("target") or "it").strip()
        if target.lower() in {"whatsapp", "wa"}:
            return whatsapp_automation.close_whatsapp()
        close_res = window_manager.close_target(target)
        return {
            "handled": True,
            "action": "close_window",
            "success": bool(close_res.get("success")),
            "speech_response": close_res.get(
                "message",
                f"Closed {target}, sir." if close_res.get("success")
                else f"I could not find an active window or file matching '{target}' to close, sir.",
            ),
        }

    if fn_name == "whatsapp_action":
        act = str(args.get("action") or "").lower()
        contact = str(args.get("contact") or "").strip()
        msg = str(args.get("message") or "").strip()
        send_now = bool(args.get("send_now", False))
        call_type = str(args.get("call_type") or "voice").lower()

        if act == "open":
            return whatsapp_automation.open_whatsapp()
        if act == "close":
            return whatsapp_automation.close_whatsapp()
        if act == "clear_typed":
            return whatsapp_automation.clear_typed_message()
        if act == "call":
            return whatsapp_automation.place_call(contact=contact, call_type=call_type)
        if act == "check_unread":
            return whatsapp_automation.check_unread_messages()
        if act == "unread_senders":
            return whatsapp_automation.get_unread_senders()
        if act == "read_messages":
            return whatsapp_automation.read_messages_from_contact(contact)
        if act == "open_chat":
            if not contact:
                return whatsapp_automation.open_whatsapp()
            return intent_dispatcher.try_dispatch(f"open {contact}'s chat", history=history)
        if act == "type_message":
            return whatsapp_automation.type_message_in_open_chat(msg, send_immediately=send_now)
        if act == "send_message":
            if not contact:
                return whatsapp_automation.type_message_in_open_chat(msg, send_immediately=True)
            if send_now and msg:
                # Open contact, type & send immediately with verification
                opened, wa_win = whatsapp_automation.ensure_whatsapp_open(timeout_sec=8.0)
                if not opened or not wa_win:
                    return {"handled": True, "action": "whatsapp_send", "success": False,
                            "speech_response": "I could not open WhatsApp right now, sir."}
                if not whatsapp_automation._search_and_open_contact(wa_win, contact):
                    return {"handled": True, "action": "whatsapp_contact_not_found", "success": False,
                            "speech_response": f"Sir, I could not find '{contact}' in your WhatsApp."}
                pending_action_manager.clear()
                res = whatsapp_automation.type_message_in_open_chat(msg, send_immediately=True)
                if res.get("success"):
                    res["contact"] = contact
                    res["speech_response"] = f"Message \"{msg}\" sent to {contact}, sir."
                return res
            prep = whatsapp_automation.prepare_message(contact, msg)
            if prep.get("success"):
                pending_action_manager.create_whatsapp_pending_action(contact, msg)
            return prep

    if fn_name == "notepad_action":
        act = str(args.get("action") or "").lower()
        txt = str(args.get("text_or_prompt") or "").strip()
        if act == "open":
            return intent_dispatcher.try_dispatch("open notepad")
        if act == "write_previous":
            prev_content = intent_dispatcher._extract_previous_content_from_history(history)
            if not prev_content:
                return {
                    "handled": True,
                    "action": "notepad_write",
                    "success": False,
                    "speech_response": "There is no previous code or response to write into Notepad right now, sir.",
                }
            return intent_dispatcher._write_raw_to_notepad(prev_content, "the previous response")
        if act == "next_line":
            return intent_dispatcher._move_notepad_next_line(txt)
        if act == "clear":
            return intent_dispatcher._handle_notepad_delete("clear notepad", "clear notepad")
        if act == "delete_lines":
            s_ln = int(args.get("start_line") or 1)
            e_ln = int(args.get("end_line") or s_ln)
            cmd = f"remove lines {s_ln} to {e_ln} in notepad"
            return intent_dispatcher._handle_notepad_delete(cmd, cmd)
        if act == "delete_first_lines":
            n = max(1, int(args.get("line_count") or 1))
            cmd = f"remove first {n} lines in notepad"
            return intent_dispatcher._handle_notepad_delete(cmd, cmd)
        if act == "delete_last_lines":
            n = max(1, int(args.get("line_count") or 1))
            cmd = f"remove last {n} lines in notepad"
            return intent_dispatcher._handle_notepad_delete(cmd, cmd)
        if act == "delete_text":
            cmd = f"remove {txt} from notepad"
            return intent_dispatcher._handle_notepad_delete(cmd, cmd.lower())
        if act == "save":
            cmd = f"save notepad file as {txt}" if txt else "save notepad file"
            return intent_dispatcher.try_dispatch(cmd)
        if act == "write_or_code":
            if txt.lower() in {"", "that", "this", "it", "the code", "above", "above code", "previous", "response"}:
                prev_content = intent_dispatcher._extract_previous_content_from_history(history)
                if prev_content:
                    return intent_dispatcher._write_raw_to_notepad(prev_content, "the previous response")
            if "\n" in txt or len(txt) > 120 or any(tok in txt for tok in ("#include", "def ", "class ", "function ", "{", "<html>")):
                return intent_dispatcher._write_raw_to_notepad(txt, "the generated content")
            if txt:
                return intent_dispatcher.try_dispatch(f"write {txt} in notepad", history=history)
            return intent_dispatcher.try_dispatch("open notepad")

    if fn_name == "gmail_action":
        act = str(args.get("action") or "").lower()
        q = str(args.get("query") or "").strip()
        unread_only = bool(args.get("unread_only", False))
        open_in_chrome = bool(args.get("open_in_chrome", False))
        if act == "open_inbox":
            res = gmail_service.open_inbox()
            return {"handled": True, "action": "gmail_open", **res}
        if act == "list_latest":
            res = gmail_service.get_unread_emails(unread_only=unread_only)
            return {"handled": True, "action": "gmail_list", **res}
        if act == "open_thread":
            res = gmail_service.open_thread_direct(q)
            return {"handled": True, "action": "gmail_thread_direct", **res}
        if act == "open_and_read":
            res = gmail_service.read_email(q or "latest")
            if open_in_chrome and res.get("success") and ("threadId" in res or "id" in res):
                tid = res.get("threadId") or res.get("id")
                gmail_service.open_email_in_chrome(tid, sender=res.get("from", ""))
            return {"handled": True, "action": "gmail_read", **res}

    if fn_name == "inspect_camera":
        q = str(args.get("question") or raw_prompt).strip()
        if any(w in q.lower() for w in ("surroundings", "room", "background", "behind", "environment")):
            res = camera_vision.describe_surroundings(q, frontend_frame_b64=camera_frame_b64)
        elif any(w in q.lower() for w in ("hold", "hand", "object", "brand", "company", "packet", "bottle", "label", "this")):
            res = camera_vision.identify_object(q, frontend_frame_b64=camera_frame_b64)
        else:
            res = camera_vision.answer_visual_question(q, frontend_frame_b64=camera_frame_b64)
        return {"handled": True, "action": "camera_vision", **res}

    if fn_name == "inspect_screen":
        q = str(args.get("question") or raw_prompt).strip()
        prep = screen_service.prepare_for_ai_analysis(q)
        if not prep.get("success"):
            return {"handled": True, "action": "screen_analyze_failed", "success": False,
                    "speech_response": prep.get("speech_response", "Could not capture a live screenshot, sir.")}
        return {
            "handled": True,
            "action": "screen_analyze",
            "image_b64": prep.get("image_b64"),
            "mime_type": prep.get("mime_type", "image/jpeg"),
            "prompt": prep.get("prompt", q),
            "active_window": prep.get("active_window", {}).get("title", "Current Window"),
            "visible_windows": prep.get("visible_windows", []),
            "speech_response": prep.get("speech_response", "Inspecting your live screen, sir."),
        }

    if fn_name == "play_or_control_youtube":
        song = str(args.get("song_or_query") or "").strip()
        ctrl = str(args.get("control_action") or "").strip()
        prof = str(args.get("chrome_profile") or "").strip() or None
        if song:
            return youtube_music_manager.play_song(song, prof)
        if ctrl:
            return youtube_music_manager.control_playback(ctrl)

    if fn_name == "lock_windows_screen":
        return intent_dispatcher.lock_windows_screen()

    if fn_name == "calculate_or_weather_or_time":
        kind = str(args.get("kind") or "math").lower()
        q = str(args.get("query") or raw_prompt).strip()
        if kind == "calculator":
            res = calculator_automation.calculate(q)
            return {"handled": True, "action": "calculator_compute", **res}
        if kind == "math":
            res = math_engine.calculate(q)
            if res.get("success"):
                return {"handled": True, "action": "math_evaluate", **res}
        if kind == "weather":
            from ..config import settings as _cfg
            res = weather_service.get_weather(q or _cfg.DEFAULT_WEATHER_CITY)
            return {"handled": True, "action": "weather", **res}
        if kind == "time":
            res = weather_service.get_current_time(q or None)
            return {"handled": True, "action": "current_time", **res}

    if fn_name == "memory_or_files_or_assistant":
        directive = str(args.get("directive") or raw_prompt).strip()
        p4_res = phase4_intent_handler.try_dispatch(directive, directive.lower(), raw_prompt) if phase4_intent_handler else None
        if (
            p4_res
            and p4_res.get("handled")
            and p4_res.get("action") not in ("recall_none", "find_file_none", "summarize_file_none")
            and not (p4_res.get("action") in ("find_file", "search_files", "summarize_file") and not p4_res.get("success", True))
        ):
            return p4_res
        # Check Phase 8 FTS5 memory & Hybrid RAG indexed documents before falling back to generic dispatch
        try:
            from ..phase8.memory_rag import memory_rag
            rag_hits = memory_rag.search_knowledge(raw_prompt or directive, limit=3)
            mem_hits = memory_rag.search_memories(raw_prompt or directive, limit=3)
            if rag_hits:
                snippets = [f"{h['citation']}: {h['content'][:320]}" for h in rag_hits]
                return {
                    "handled": True,
                    "action": "rag_search",
                    "success": True,
                    "result": rag_hits,
                    "speech_response": "From indexed project knowledge, sir: " + " | ".join(snippets),
                }
            if mem_hits:
                m0 = mem_hits[0]
                return {
                    "handled": True,
                    "action": "recall",
                    "success": True,
                    "result": mem_hits,
                    "speech_response": f"According to stored memory ({m0['category']}/{m0['key']}): {m0['value']}, sir.",
                }
        except Exception:
            pass
        if p4_res and p4_res.get("handled"):
            return p4_res
        # Do NOT route generic text search into UI in-app typing if no desktop app action requested
        low_d = directive.lower()
        if any(w in low_d for w in ("memory", "remember", "forget", "task", "reminder", "note", "briefing", "agenda", "file", "folder", "pdf", "doc")):
            d_res = intent_dispatcher.try_dispatch(directive)
            if d_res:
                return d_res
        return None

    if fn_name == "autonomous_browser_task":
        from ..phase11.browser_agent import browser_agent
        res = browser_agent.run(
            goal=str(args.get("goal") or raw_prompt),
            start_url=str(args.get("start_url") or ""),
            chrome_profile=str(args.get("chrome_profile") or ""),
        )
        return {"handled": True, "action": "autonomous_browser_run", **res}

    if fn_name == "autonomous_desktop_task":
        from ..phase11.computer_agent import computer_agent
        res = computer_agent.run(goal=str(args.get("goal") or raw_prompt))
        return {"handled": True, "action": "autonomous_desktop_run", **res}

    if fn_name == "offline_analyze_file":
        from ..phase11.local_llm import local_llm_engine
        res = local_llm_engine.analyze_file(
            str(args.get("file_path") or raw_prompt),
            question=str(args.get("question") or ""),
        )
        return {"handled": True, "action": "offline_file_analyze", **res}

    return None


def _dynamic_phase7_specs(prompt: str = "") -> List[Dict[str, Any]]:
    """Collect dynamically discovered MCP tools & relevant enabled skills cleanly."""
    extra: List[Dict[str, Any]] = []
    try:
        from ..phase7.mcp_registry import mcp_registry
        for t in mcp_registry.select_relevant_tools(prompt, max_tools=10):
            extra.append(t.to_tool_spec())
    except Exception:
        pass
    try:
        from ..phase7.skills import skill_manager
        extra.extend(skill_manager.select_skill_tool_specs(prompt, max_tools=4))
    except Exception:
        pass
    return extra


def _build_gemini_tool(prompt: str = ""):
    from google.genai import types

    type_map = {
        "string": types.Type.STRING,
        "integer": types.Type.INTEGER,
        "boolean": types.Type.BOOLEAN,
        "number": types.Type.NUMBER,
        "array": types.Type.ARRAY,
        "object": types.Type.OBJECT,
    }

    def _to_schema(spec: Dict[str, Any]) -> types.Schema:
        s_type = type_map.get(str(spec.get("type", "object")).lower(), types.Type.OBJECT)
        if s_type == types.Type.ARRAY:
            items_raw = spec.get("items") if isinstance(spec.get("items"), dict) else {"type": "string"}
            return types.Schema(
                type=types.Type.ARRAY,
                description=spec.get("description", ""),
                items=_to_schema(items_raw),
            )
        if s_type == types.Type.OBJECT:
            props = {}
            for k, v in (spec.get("properties") or {}).items():
                if isinstance(v, dict):
                    props[k] = _to_schema(v)
            return types.Schema(
                type=types.Type.OBJECT,
                description=spec.get("description", ""),
                properties=props,
                required=list(spec.get("required") or []),
            )
        return types.Schema(
            type=s_type,
            description=spec.get("description", ""),
            enum=spec.get("enum"),
        )

    all_specs = list(TOOL_SPECS) + _dynamic_phase7_specs(prompt)
    decls = [
        types.FunctionDeclaration(
            name=s["name"],
            description=s["description"],
            parameters=_to_schema(s["parameters"]),
        )
        for s in all_specs
    ]
    return types.Tool(function_declarations=decls)


def _build_openai_tools(prompt: str = "") -> List[Dict[str, Any]]:
    all_specs = list(TOOL_SPECS) + _dynamic_phase7_specs(prompt)
    return [
        {
            "type": "function",
            "function": {
                "name": s["name"],
                "description": s["description"],
                "parameters": s["parameters"],
            },
        }
        for s in all_specs
    ]


async def dispatch_via_llm_tools(
    prompt: str,
    history: Optional[List[Dict[str, str]]] = None,
    camera_frame_b64: Optional[str] = None,
) -> Optional[Dict[str, Any]]:
    """
    Uses native LLM function calling (Gemini primary with Groq failover) to map natural,
    casual, or broken-English user requests to verified real Python desktop tools.
    Returns execution dict if a tool matched; otherwise None so normal chat streams cleanly.
    """
    from google.genai import types
    from ..services.gemini_service import gemini_service, record_model_error
    from ..services.groq_service import groq_service
    from ..services.ai_failover import ai_failover

    recent_history = (history or [])[-4:]

    # Enforce Emergency Stop BEFORE invoking any LLM tool router
    from ..security.gateway import security_gateway
    if security_gateway.is_emergency_stopped():
        return {
            "handled": True,
            "action": "security_blocked",
            "blocked": True,
            "success": False,
            "speech_response": "Blocked: Emergency Stop is active. Reset Emergency Stop to resume automations, sir.",
        }

    # 0. Phase 11 Offline Routing: when disconnected/offline, NEVER hit external cloud APIs!
    from ..phase11.local_llm import local_llm_engine
    effectively_offline = local_llm_engine.is_effectively_offline()

    # 1. Try Gemini native Function Calling across verified healthy Flash models (online only)
    if not effectively_offline and gemini_service.is_available and gemini_service.client and ai_failover.gemini_breaker.allow_request():
        g_tool = _build_gemini_tool(prompt)
        contents = gemini_service._build_contents(prompt, recent_history)
        cfg = types.GenerateContentConfig(
            system_instruction=TOOL_ROUTER_SYSTEM_PROMPT,
            tools=[g_tool],
            temperature=0.1,
            max_output_tokens=400,
        )
        last_err: Optional[Exception] = None
        for model_name in gemini_service._candidate_models():
            try:
                res = await asyncio.to_thread(
                    gemini_service.client.models.generate_content,
                    model=model_name,
                    contents=contents,
                    config=cfg,
                )
                ai_failover.gemini_breaker.record_success(1.0)
                parts = (
                    res.candidates[0].content.parts
                    if res.candidates and res.candidates[0].content
                    else []
                )
                fn_calls = [p.function_call for p in (parts or []) if getattr(p, "function_call", None)]
                if fn_calls:
                    fc = fn_calls[0]
                    fn_args = dict(fc.args) if fc.args else {}
                    import time as _t
                    _t0 = _t.time()
                    tool_res = await asyncio.to_thread(
                        _execute_tool, fc.name, fn_args, prompt, camera_frame_b64, history
                    )
                    if tool_res and tool_res.get("handled"):
                        tool_res.setdefault("via_tool_caller", f"gemini:{model_name}")
                        try:
                            from ..phase8.trace_store import trace_store
                            um = getattr(res, "usage_metadata", None)
                            trace_store.record_quick_trace(
                                source="desktop_tool",
                                query=prompt,
                                response_preview=tool_res.get("speech_response", ""),
                                model=model_name,
                                provider="gemini_tools",
                                status="completed" if tool_res.get("success", True) else "failed",
                                latency_ms=(_t.time() - _t0) * 1000.0,
                                prompt_tokens=int(getattr(um, "prompt_token_count", 0) or 0),
                                completion_tokens=int(getattr(um, "candidates_token_count", 0) or 0),
                                total_tokens=int(getattr(um, "total_token_count", 0) or 0),
                                steps=[{
                                    "step_type": "desktop_tool",
                                    "name": fc.name,
                                    "status": "ok" if tool_res.get("success", True) else "error",
                                    "latency_ms": (_t.time() - _t0) * 1000.0,
                                    "input_preview": str(fn_args)[:250],
                                    "output_preview": str(tool_res.get("speech_response", ""))[:250],
                                }],
                            )
                        except Exception:
                            pass
                        return tool_res
                # Conversational query (Gemini explicitly chose not to invoke any tool)
                return None
            except Exception as e:
                last_err = e
                logger.warning(f"[JARVIS_TOOLS] Gemini '{model_name}' tool-call error: {e}")
                if gemini_service._is_retryable_model_error(e):
                    record_model_error(model_name, e)
                else:
                    break
        if last_err is not None:
            ai_failover.gemini_breaker.record_failure(last_err)

    # 2. Failover: Groq native OpenAI-compatible tool calling (online only)
    if not effectively_offline and groq_service.is_available and groq_service.client:
        oai_tools = _build_openai_tools(prompt)
        messages: List[Dict[str, str]] = [{"role": "system", "content": TOOL_ROUTER_SYSTEM_PROMPT}]
        for m in recent_history:
            c = (m.get("content") or "").strip()
            if c:
                messages.append({"role": "user" if m.get("role") == "user" else "assistant", "content": c})
        messages.append({"role": "user", "content": prompt})

        for q_model in groq_service._candidate_models():
            try:
                resp = await asyncio.to_thread(
                    groq_service.client.chat.completions.create,
                    model=q_model,
                    messages=messages,
                    tools=oai_tools,
                    tool_choice="auto",
                    temperature=0.1,
                    max_tokens=400,
                )
                ai_failover.groq_breaker.record_success(0.5)
                msg_obj = resp.choices[0].message
                tcalls = getattr(msg_obj, "tool_calls", None)
                if tcalls:
                    tc = tcalls[0]
                    fn_name = tc.function.name
                    try:
                        fn_args = json.loads(tc.function.arguments or "{}")
                    except Exception:
                        fn_args = {}
                    tool_res = await asyncio.to_thread(
                        _execute_tool, fn_name, fn_args, prompt, camera_frame_b64, history
                    )
                    if tool_res and tool_res.get("handled"):
                        tool_res.setdefault("via_tool_caller", f"groq:{q_model}")
                        return tool_res
                return None
            except Exception as qe:
                logger.warning(f"[JARVIS_TOOLS] Groq '{q_model}' tool-call error: {qe}")

    # 3. Phase 11 Complete Offline Structured Tool Calling (Qwen2.5-1.5B via llama-cpp-python)
    if local_llm_engine.is_model_available():
        offline_specs = [
            s for s in TOOL_SPECS
            if s["name"] not in ("autonomous_browser_task", "gmail_action", "play_or_control_youtube", "inspect_camera", "inspect_screen")
        ]
        selected = await asyncio.to_thread(
            local_llm_engine.select_tool_call, prompt, offline_specs, recent_history
        )
        if selected:
            fn_name, fn_args = selected
            tool_res = await asyncio.to_thread(
                _execute_tool, fn_name, fn_args, prompt, camera_frame_b64, history
            )
            if tool_res and tool_res.get("handled"):
                tool_res.setdefault("via_tool_caller", f"local_llm:{local_llm_engine.get_status().get('loaded_model') or 'qwen2.5-1.5b'}")
                tool_res["offline"] = True
                return tool_res

    return None
