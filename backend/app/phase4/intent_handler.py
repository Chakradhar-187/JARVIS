"""
JARVIS Phase 4: Intent Handler
Handles Phase 4 natural language directives:
- Long-Term Memory (remember, recall, forget, list)
- File Intelligence (search, read, open, summarize)
- Personal Assistant (tasks, reminders, notes, daily briefing)
- Screen Intelligence & Context (active window, screen analysis)
Deterministic, fast (<2ms), clean integration.
"""

import re
import logging
from typing import Optional, Dict, Any

from .memory.memory_service import memory_service
from .files.file_service import file_service
from .assistant.assistant_service import assistant_service
from .screen.screen_service import screen_service
from .context.context_service import context_service

logger = logging.getLogger("jarvis.phase4_intent")


class Phase4IntentHandler:
    """
    Parses and dispatches Phase 4 conversational directives.
    Returns None if the directive is not a Phase 4 action.
    """

    def try_dispatch(self, text: str, tl: str, raw: str) -> Optional[Dict[str, Any]]:
        from ..security.gateway import security_gateway
        if security_gateway.is_emergency_stopped():
            return {
                "handled": True,
                "action": "security_blocked",
                "blocked": True,
                "success": False,
                "speech_response": "Blocked: Emergency Stop is currently active. Reset Emergency Stop to resume, sir.",
            }
        # Update context service with active window on every command
        try:
            active_info = screen_service._get_active_window_info()
            if active_info.get("pid"):
                context_service.update_context(active_info)
        except Exception:
            pass

        # ------------------------------------------------------------------
        # 1. SCREEN INTELLIGENCE & CONTEXT
        # ------------------------------------------------------------------
        if any(tl.startswith(prefix) for prefix in [
            "what app is open", "what app is currently open", "which app is open", "what app am i on",
            "what window is open", "what window is currently open", "what is the active window",
            "what is active", "what app am i using", "what window is focused"
        ]):
            ctx = screen_service.get_active_context()
            win = ctx.get("active_window", {})
            title = win.get("title", "Unknown")
            proc = win.get("process", "unknown")
            ctype = ctx.get("context_type", "generic")
            return {
                "handled": True,
                "action": "active_context",
                "result": ctx,
                "speech_response": f"The active window is {title}, running process {proc}, in category {ctype}, sir."
            }

        # Catch explicit screen vision questions including:
        # "can you see my screen", "are you seeing my screen", "what is on the screen",
        # "what video am i watching", "what is written in notepad", "what is running in terminal"
        is_screen_query = (
            any(phrase in tl for phrase in [
                "look at my screen", "look at the screen", "see my screen", "see the screen",
                "can you see my screen", "do you see my screen", "are you seeing my screen",
                "check my screen", "what is on my screen", "what's on my screen", "whats on my screen",
                "what is on the screen", "what's on the screen",
                "what do you see on my screen", "what is currently on my screen", "analyze my screen",
                "analyse my screen", "read my screen", "describe my screen", "explain what is on my screen",
                "explain my screen", "explain this error", "what error is this", "take a screenshot and analyze",
                "what's currently open on my screen", "what is currently open on my screen",
                "what is open on my screen", "what's open on my screen",
                "what am i watching", "which video am i watching", "what video is playing",
                "what is written in notepad", "what is in notepad", "what is running in terminal",
            ])
            or bool(re.search(r"\b(?:see|look\s+at|read|analy[sz]e|check|describe|inspect)\b.*\b(?:my\s+|the\s+)?screen\b", tl))
        )
        if is_screen_query:
            prep = screen_service.prepare_for_ai_analysis(text)
            if not prep.get("success"):
                return {
                    "handled": True,
                    "action": "screen_analyze_failed",
                    "speech_response": "I was unable to capture a live screenshot of your screen, sir."
                }
            active_title = prep.get("active_window", {}).get("title", "Current Window")
            # Return screen_analyze action with captured image and prompt
            return {
                "handled": True,
                "action": "screen_analyze",
                "image_b64": prep.get("image_b64"),
                "mime_type": prep.get("mime_type", "image/jpeg"),
                "prompt": prep.get("prompt", text),
                "active_window": active_title,
                "visible_windows": prep.get("visible_windows", []),
                "speech_response": f"I have inspected your screen showing '{active_title}'. Systems are analyzing the display, sir."
            }

        # ------------------------------------------------------------------
        # 2. LONG-TERM MEMORY
        # ------------------------------------------------------------------
        # Remember that X is Y / Remember X is Y / Remember my X is Y
        rem_match = re.search(
            r"^(?:remember|note|store)\s+(?:that\s+)?(?:my\s+)?(.+)", tl, re.IGNORECASE
        )
        if rem_match and not any(tl.startswith(ex) for ex in ["remember to", "remember task"]):
            content = rem_match.group(1).strip()
            # Determine category and key-value split
            category = "preference"
            key = content
            val = content

            # Check separators: " is ", " are ", " =", ":"
            for sep in [" is ", " are ", " = ", ": "]:
                if sep in content:
                    parts = content.split(sep, 1)
                    key = parts[0].strip()
                    val = parts[1].strip()
                    break

            if "chrome profile" in key.lower() or "browser" in key.lower() or "app" in key.lower():
                category = "app"
            elif "project" in key.lower() or "code" in key.lower():
                category = "project"
            elif any(w in key.lower() for w in ["music", "song", "theme", "color", "voice", "like", "favorite"]):
                category = "preference"
            else:
                category = "info"

            res = memory_service.remember(category=category, key=key, value=val)
            if res.get("status") == "blocked":
                return {
                    "handled": True,
                    "action": "memory_blocked",
                    "speech_response": "For your security, I cannot store sensitive credentials or passwords in long-term memory, sir."
                }
            return {
                "handled": True,
                "action": "remember",
                "result": res,
                "speech_response": f"I have committed that to memory: {key} is {val}, sir."
            }

        # Recall memories: "what is my X" / "what do you remember about X" / "recall X"
        rec_match = re.search(
            r"^(?:what do you remember about|what do you know about|recall|what is my|what are my)\s+(.+)",
            tl,
            re.IGNORECASE,
        )
        if rec_match and not any(tl.startswith(ex) for ex in [
            "what are my tasks", "what are my reminders", "what is my agenda"
        ]):
            target = rec_match.group(1).strip()
            target = re.sub(r"\b(please|jarvis|sir|\?)\b", "", target).strip()
            results = memory_service.recall(target, limit=3)
            if results:
                best = results[0]
                resp = f"I recall that {best['key']} is {best['value']}, sir."
                if len(results) > 1:
                    extra = ", and ".join([f"{r['key']}: {r['value']}" for r in results[1:]])
                    resp += f" I also have records for: {extra}."
                return {
                    "handled": True,
                    "action": "recall",
                    "result": results,
                    "speech_response": resp
                }
            else:
                if "what do you know about" in tl.lower():
                    try:
                        from ..phase8.memory_rag import memory_rag
                        rag_hits = memory_rag.knowledge.search(target, limit=2)
                        if rag_hits:
                            top = rag_hits[0]
                            return {
                                "handled": True,
                                "action": "rag_search",
                                "result": rag_hits,
                                "speech_response": (
                                    f"From document {top['citation']}: {top['content'][:320]}"
                                ),
                            }
                    except Exception:
                        pass
                return {
                    "handled": True,
                    "action": "recall_none",
                    "speech_response": f"I do not have any stored memories regarding '{target}', sir."
                }

        # Forget memory (Tiered approval required for deletions)
        forget_match = re.search(
            r"^(?:forget|delete memory|remove memory)\s+(?:that\s+)?(.+)", tl, re.IGNORECASE
        )
        if forget_match:
            key = forget_match.group(1).strip()
            key = re.sub(r"\b(please|jarvis|sir)\b", "", key).strip()
            def _do_forget():
                res = memory_service.forget(key)
                if res.get("deleted") is True or res.get("deleted_count", 0) > 0:
                    return {
                        "handled": True,
                        "action": "forget",
                        "result": res,
                        "speech_response": f"I have removed '{key}' from my memory banks, sir."
                    }
                return {
                    "handled": True,
                    "action": "forget_none",
                    "speech_response": f"I found no memory entries matching '{key}' to delete, sir."
                }
            return security_gateway.execute_guarded(
                "memory_forget",
                {"key": key},
                _do_forget,
                source="phase4_intent",
            )

        # Memory summary
        if tl in ["list memories", "show memories", "what memories do you have", "what do you remember"]:
            summary = memory_service.get_summary()
            count = len(memory_service.list_all())
            return {
                "handled": True,
                "action": "memory_summary",
                "result": {"summary": summary, "count": count},
                "speech_response": f"You have {count} items stored in memory, sir. " + (summary[:150] if count > 0 else "")
            }

        # ------------------------------------------------------------------
        # 3. FILE INTELLIGENCE
        # ------------------------------------------------------------------
        # Find file / Search for file
        find_match = re.search(
            r"^(?:find|search for)\s+(?:the\s+)?(?:my\s+)?(?:file|document|pdf|notes?)\s+(.+)",
            tl,
            re.IGNORECASE,
        ) or re.search(r"^find\s+my\s+(.+?)\s+(?:file|document|pdf|notes?)", tl, re.IGNORECASE)
        if find_match:
            query = find_match.group(1).strip()
            query = re.sub(r"\b(please|jarvis|sir)\b", "", query).strip()
            res = file_service.find_file(query)
            if res.get("success") and res.get("files"):
                f = res["files"][0]
                return {
                    "handled": True,
                    "action": "find_file",
                    "result": res,
                    "speech_response": f"I located {f['name']} at {f['path']} ({f['size_kb']} KB), sir."
                }
            return {
                "handled": True,
                "action": "find_file_none",
                "speech_response": f"I could not locate any approved documents or files matching '{query}', sir."
            }

        # Open file
        open_file_match = re.search(
            r"^open\s+(?:the\s+)?(?:file|document|pdf)\s+(.+)", tl, re.IGNORECASE
        )
        if open_file_match:
            query = open_file_match.group(1).strip()
            query = re.sub(r"\b(please|jarvis|sir)\b", "", query).strip()
            find_res = file_service.find_file(query)
            if find_res.get("success") and find_res.get("files"):
                path = find_res["files"][0]["path"]
                open_res = file_service.open_file(path)
                return {
                    "handled": True,
                    "action": "open_file",
                    "result": open_res,
                    "speech_response": open_res.get("speech_response", f"Opened {find_res['files'][0]['name']}, sir.")
                }
            return {
                "handled": True,
                "action": "open_file_none",
                "speech_response": f"I could not locate file '{query}' to open, sir."
            }

        # Summarize file
        sum_match = re.search(
            r"^(?:summarize|read|explain)\s+(?:the\s+)?(?:file|document|pdf)\s+(.+)", tl, re.IGNORECASE
        )
        if sum_match:
            query = sum_match.group(1).strip()
            query = re.sub(r"\b(please|jarvis|sir)\b", "", query).strip()
            find_res = file_service.find_file(query)
            if find_res.get("success") and find_res.get("files"):
                path = find_res["files"][0]["path"]
                sum_res = file_service.summarize_file(path)
                return {
                    "handled": True,
                    "action": "summarize_file",
                    "result": sum_res,
                    "speech_response": sum_res.get("speech_response", f"Summary of {find_res['files'][0]['name']} prepared, sir.")
                }
            return {
                "handled": True,
                "action": "summarize_file_none",
                "speech_response": f"Could not find document '{query}' to summarize, sir."
            }

        # ------------------------------------------------------------------
        # 4. PERSONAL ASSISTANT
        # ------------------------------------------------------------------
        # Reminders: remind me to X [at/in/by/every Y]
        remind_match = re.search(
            r"^(?:remind me to|set a reminder to|create a reminder to|remind me)\s+(.+)", tl, re.IGNORECASE
        )
        if remind_match:
            rem_text = remind_match.group(1).strip()
            due_text = ""
            if " every " in rem_text:
                parts = rem_text.split(" every ", 1)
                rem_text = parts[0].strip()
                due_text = "every " + parts[1].strip()
                try:
                    from ..phase9.scheduler import persistent_scheduler
                    p9_res = persistent_scheduler.schedule_job(
                        name=f"Reminder: {rem_text[:80]}",
                        job_type="reminder",
                        payload={"title": rem_text},
                        schedule_text=due_text,
                        created_by="voice_intent",
                    )
                    if p9_res.get("success"):
                        return {
                            "handled": True,
                            "action": "create_recurring_reminder",
                            "result": p9_res,
                            "speech_response": p9_res.get("speech_response", f"Recurring reminder set for {rem_text}, sir."),
                        }
                except Exception:
                    pass
            for prep in [" at ", " on ", " in ", " by "]:
                if prep in rem_text:
                    parts = rem_text.split(prep, 1)
                    rem_text = parts[0].strip()
                    due_text = parts[1].strip()
                    break
            res = assistant_service.create_reminder(title=rem_text, due_text=due_text)
            return {
                "handled": True,
                "action": "create_reminder",
                "result": res,
                "speech_response": res.get("speech_response", f"Reminder set for {rem_text}, sir.")
            }

        if any(tl == q for q in ["list reminders", "show reminders", "what are my reminders", "my reminders"]):
            res = assistant_service.list_reminders()
            return {
                "handled": True,
                "action": "list_reminders",
                "result": res,
                "speech_response": res.get("speech_response", "Here are your active reminders, sir.")
            }

        # Tasks: create a task / add a task / add task
        task_add_match = re.search(
            r"^(?:create a task|add a task|add task|create task)\s+(?:to\s+)?(.+)", tl, re.IGNORECASE
        )
        if task_add_match:
            task_title = task_add_match.group(1).strip()
            task_title = re.sub(r"\b(please|jarvis|sir)\b", "", task_title).strip()
            res = assistant_service.create_task(title=task_title)
            return {
                "handled": True,
                "action": "create_task",
                "result": res,
                "speech_response": res.get("speech_response", f"Task '{task_title}' added to your list, sir.")
            }

        if any(tl == q for q in ["list tasks", "show tasks", "what are my tasks", "my tasks", "show my tasks"]):
            res = assistant_service.list_tasks()
            return {
                "handled": True,
                "action": "list_tasks",
                "result": res,
                "speech_response": res.get("speech_response", "Here are your tasks, sir.")
            }

        task_done_match = re.search(
            r"^(?:complete task|mark task|finish task)\s+(?:number\s+|#)?(\d+)", tl, re.IGNORECASE
        )
        if task_done_match:
            tid = int(task_done_match.group(1))
            res = assistant_service.complete_task(tid)
            return {
                "handled": True,
                "action": "complete_task",
                "result": res,
                "speech_response": res.get("speech_response", f"Task {tid} marked as complete, sir.")
            }

        # Notes: create a note / take a note
        note_match = re.search(
            r"^(?:take a note|create a note|create note|add note|new note)\s+(.+)", tl, re.IGNORECASE
        )
        if note_match:
            raw_note = note_match.group(1).strip()
            title = "Quick Note"
            content = raw_note
            for sep in [" that ", " about ", " titled ", ": "]:
                if sep in raw_note:
                    parts = raw_note.split(sep, 1)
                    title = parts[0].strip()
                    content = parts[1].strip()
                    break
            res = assistant_service.create_note(title=title, content=content)
            return {
                "handled": True,
                "action": "create_note",
                "result": res,
                "speech_response": res.get("speech_response", "Note saved, sir.")
            }

        note_search_match = re.search(
            r"^(?:search notes for|search note for|find note)\s+(.+)", tl, re.IGNORECASE
        )
        if note_search_match:
            query = note_search_match.group(1).strip()
            res = assistant_service.search_notes(query)
            return {
                "handled": True,
                "action": "search_notes",
                "result": res,
                "speech_response": res.get("speech_response", f"Searched notes for {query}, sir.")
            }

        if any(tl == q for q in ["list notes", "show notes", "my notes", "show my notes"]):
            res = assistant_service.list_notes()
            return {
                "handled": True,
                "action": "list_notes",
                "result": res,
                "speech_response": res.get("speech_response", "Here are your saved notes, sir.")
            }

        # Daily briefing / Agenda
        if any(tl == q for q in [
            "daily summary", "daily briefing", "what is on my agenda",
            "what is my agenda", "today's briefing", "agenda", "briefing"
        ]):
            res = assistant_service.get_daily_summary()
            return {
                "handled": True,
                "action": "daily_summary",
                "result": res,
                "speech_response": res.get("speech_response", "Here is your daily briefing, sir.")
            }

        return None


phase4_intent_handler = Phase4IntentHandler()
