"""
Phase 21 Windows Audio & Bluetooth Device Manager.

Root-cause findings addressed:
  - Previously, the frontend created an AudioContext pinned only to the default OS sink
    without calling `setSinkId()` or listening to `devicechange` events — causing silent
    playback into disconnected/wrong sinks when Bluetooth earphones connect or switch.
  - On Windows 11, Bluetooth headsets expose separate A2DP Stereo (high-volume output) and
    HFP Hands-Free (8/16 kHz mono mic+speaker) endpoints. Keeping a mic open collapses BT
    output to quiet/inaudible HFP.

This module provides:
  - Clean enumeration of Windows audio inputs & outputs classified as:
      laptop_mic | bluetooth_mic | external_mic | laptop_speakers | bluetooth_output | external_output
  - Active Windows default speaker detection via pycaw / sounddevice
  - Paired vs currently connected Bluetooth headset awareness (non-blocking)
  - Persisted preferences in backend/data/phase21_audio_prefs.json (git-ignored)
  - Crisp synthesized test chime WAV (440 -> 587 -> 880 Hz) for instant audibility testing
"""

from __future__ import annotations

import io
import json
import logging
import os
import re
import threading
import wave
from pathlib import Path
from typing import Any, Dict, List, Optional

import numpy as np

from ..config import settings

logger = logging.getLogger("jarvis.phase21.audio")

PREFS_PATH = (Path(settings.DATA_DIR) / "phase21_audio_prefs.json").resolve()
_BT_KEYWORDS = (
    "bluetooth", "airdopes", "buds", "bullets", "wireless", "headset", "hands-free",
    "earphone", "earbud", "airpods", "bthhfenum", "tws", "neckband", "dubstep", "noise",
    "realme", "oneplus", "boat", "jbl", "sony", "wh-", "wf-",
)
_LAPTOP_SPK_KEYWORDS = ("realtek", "speakers", "internal", "sst")


def _classify_device(name: str, *, is_input: bool, hostapi: str = "") -> Dict[str, Any]:
    low = (name or "").lower()
    is_bt = any(k in low for k in _BT_KEYWORDS)
    is_hfp = "hands-free" in low or "bthhfenum" in low
    if is_input:
        kind = "bluetooth_mic" if is_bt else ("laptop_mic" if any(k in low for k in ("array", "realtek", "internal", "mic")) else "external_mic")
    else:
        if is_bt:
            kind = "bluetooth_hfp_output" if is_hfp else "bluetooth_a2dp_output"
        elif any(k in low for k in _LAPTOP_SPK_KEYWORDS):
            kind = "laptop_speakers"
        else:
            kind = "external_output"
    return {"kind": kind, "is_bluetooth": is_bt, "is_hfp": is_hfp, "hostapi": hostapi}


def _clean_dev_label(raw: str) -> str:
    txt = re.sub(r"[\r\n]+", " ", raw or "").strip()
    m = re.search(r";\(([^)]+)\)", txt)
    if m:
        return f"{m.group(1).strip()} (Hands-Free)"
    return txt


def build_test_chime_wav(sample_rate: int = 44100) -> bytes:
    """Generate a pleasant, loud, unmistakable 3-tone confirmation chime (C5-E5-G5) WAV."""
    freqs = (523.25, 659.25, 783.99)
    tone_sec = 0.16
    gap_sec = 0.04
    parts: List[np.ndarray] = []
    # 45ms lead-in wakes Bluetooth A2DP DAC smoothly without clipping the first tone
    parts.append(np.zeros(int(sample_rate * 0.045), dtype=np.float32))
    for f in freqs:
        n = int(sample_rate * tone_sec)
        t = np.arange(n, dtype=np.float32) / float(sample_rate)
        env = np.ones(n, dtype=np.float32)
        fade = max(1, int(sample_rate * 0.012))
        env[:fade] = np.linspace(0.0, 1.0, fade, dtype=np.float32)
        env[-fade:] = np.linspace(1.0, 0.0, fade, dtype=np.float32)
        wave_seg = 0.72 * np.sin(2.0 * np.pi * f * t) * env
        parts.append(wave_seg)
        parts.append(np.zeros(int(sample_rate * gap_sec), dtype=np.float32))
    full = np.clip(np.concatenate(parts), -0.95, 0.95)
    pcm = (full * 32767.0).astype("<i2")
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(pcm.tobytes())
    return buf.getvalue()


class AudioDeviceManager:
    def __init__(self, *, prefs_path: Optional[Path] = None) -> None:
        self._lock = threading.RLock()
        self._prefs_path = (prefs_path or PREFS_PATH).resolve()
        self._prefs: Dict[str, Any] = {
            "input_device_id": "default",
            "input_device_label": "Auto (System Default)",
            "output_device_id": "default",
            "output_device_label": "Auto (System Default)",
            "output_volume": 0.92,
            "prefer_a2dp_output": True,
        }
        self._load_prefs()

    def _load_prefs(self) -> None:
        try:
            if self._prefs_path.exists():
                raw = json.loads(self._prefs_path.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    self._prefs.update(raw)
        except Exception:
            pass

    def _save_prefs(self) -> None:
        try:
            self._prefs_path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self._prefs_path.with_suffix(".tmp")
            tmp.write_text(json.dumps(self._prefs, indent=2), encoding="utf-8")
            os.replace(tmp, self._prefs_path)
        except Exception as exc:
            logger.debug("Could not persist audio prefs: %s", exc)

    def get_preferences(self) -> Dict[str, Any]:
        with self._lock:
            return dict(self._prefs)

    def update_preferences(self, updates: Dict[str, Any]) -> Dict[str, Any]:
        allowed = {
            "input_device_id",
            "input_device_label",
            "output_device_id",
            "output_device_label",
            "output_volume",
            "prefer_a2dp_output",
        }
        with self._lock:
            for k, v in (updates or {}).items():
                if k in allowed and v is not None:
                    if k == "output_volume":
                        self._prefs[k] = round(max(0.05, min(1.0, float(v))), 2)
                    else:
                        self._prefs[k] = v
            self._save_prefs()
            return dict(self._prefs)

    def enumerate_devices(self) -> Dict[str, Any]:
        inputs: List[Dict[str, Any]] = []
        outputs: List[Dict[str, Any]] = []
        bt_paired_hfp: List[str] = []
        default_input_name = ""
        default_output_name = ""
        seen_in = set()
        seen_out = set()

        try:
            import sounddevice as sd

            hostapis = [h.get("name", "") for h in sd.query_hostapis()]
            def_in, def_out = sd.default.device
            devs = sd.query_devices()
            for idx, d in enumerate(devs):
                api = hostapis[d["hostapi"]] if 0 <= d["hostapi"] < len(hostapis) else ""
                raw_name = str(d.get("name") or "")
                clean = _clean_dev_label(raw_name)
                if not clean or "sound mapper" in clean.lower() or "primary sound" in clean.lower():
                    continue
                if "hands-free" in clean.lower() and api == "Windows WDM-KS":
                    bt_base = re.sub(r"\s*\(Hands-Free\)$", "", clean, flags=re.IGNORECASE).strip()
                    if bt_base and bt_base not in bt_paired_hfp:
                        bt_paired_hfp.append(bt_base)
                    continue
                # Prefer clean WASAPI / MME endpoints over raw WDM-KS duplicates
                if api == "Windows WDM-KS":
                    continue
                if d.get("max_input_channels", 0) > 0:
                    key = clean.lower()
                    if key not in seen_in:
                        seen_in.add(key)
                        meta = _classify_device(raw_name, is_input=True, hostapi=api)
                        is_def = (idx == def_in)
                        if is_def:
                            default_input_name = clean
                        inputs.append({
                            "index": idx,
                            "name": clean,
                            "channels": int(d["max_input_channels"]),
                            "sample_rate": int(d.get("default_samplerate") or 48000),
                            "is_default": is_def,
                            **meta,
                        })
                if d.get("max_output_channels", 0) > 0:
                    key = clean.lower()
                    if key not in seen_out:
                        seen_out.add(key)
                        meta = _classify_device(raw_name, is_input=False, hostapi=api)
                        is_def = (idx == def_out)
                        if is_def:
                            default_output_name = clean
                        outputs.append({
                            "index": idx,
                            "name": clean,
                            "channels": int(d["max_output_channels"]),
                            "sample_rate": int(d.get("default_samplerate") or 48000),
                            "is_default": is_def,
                            **meta,
                        })
        except Exception as exc:
            logger.debug("sounddevice enumeration skipped: %s", exc)

        # Windows active default speaker & mute/volume snapshot via pycaw
        win_speaker = default_output_name
        win_vol_pct = None
        win_muted = None
        try:
            from pycaw.pycaw import AudioUtilities

            spk = AudioUtilities.GetSpeakers()
            if spk is not None:
                win_speaker = str(getattr(spk, "FriendlyName", "") or win_speaker)
                ep = getattr(spk, "EndpointVolume", None)
                if ep is not None:
                    win_vol_pct = round(float(ep.GetMasterVolumeLevelScalar()) * 100.0, 1)
                    win_muted = bool(ep.GetMute())
        except Exception:
            pass

        bt_connected_now = any(d["is_bluetooth"] for d in outputs) or any(d["is_bluetooth"] for d in inputs)
        diagnosis = (
            "Bluetooth audio endpoint is active. Use A2DP Stereo output with laptop mic (or let JARVIS pause mic during TTS) for loudest clarity."
            if bt_connected_now
            else (
                f"No Bluetooth earphone currently connected to Windows ({len(bt_paired_hfp)} paired headset profile(s) detected offline). "
                f"Active output is '{win_speaker or 'Default'}'. Connect your earphones in Windows Bluetooth settings and click Refresh."
                if bt_paired_hfp
                else f"Using '{win_speaker or 'System Default'}'."
            )
        )
        return {
            "inputs": inputs,
            "outputs": outputs,
            "active_default_input": default_input_name,
            "active_default_output": win_speaker,
            "windows_volume_pct": win_vol_pct,
            "windows_muted": win_muted,
            "bluetooth_connected_now": bt_connected_now,
            "paired_bluetooth_headsets": bt_paired_hfp,
            "diagnosis": diagnosis,
            "preferences": self.get_preferences(),
        }

    def play_test_tone_server(self, *, device_index: Optional[int] = None) -> Dict[str, Any]:
        """Play a crisp confirmation chime through the specified (or default) Windows output device."""
        wav_bytes = build_test_chime_wav(44100)
        try:
            import sounddevice as sd
            import soundfile as sf

            data, sr = sf.read(io.BytesIO(wav_bytes), dtype="float32")
            sd.play(data, sr, device=device_index)
            sd.wait()
            return {"success": True, "device_index": device_index, "duration_sec": round(len(data) / float(sr), 2)}
        except Exception as exc:
            return {"success": False, "error": str(exc)}

    def boost_audio_sessions(self, *, min_master_pct: Optional[int] = 75) -> Dict[str, Any]:
        """Unmute/boost browser/Python WASAPI sessions and optionally ensure master endpoint isn't muted or near-zero."""
        repaired_sessions: List[str] = []
        master_before: Optional[float] = None
        master_after: Optional[float] = None
        was_muted: Optional[bool] = None
        speaker_name = "Default"
        com_init = False
        try:
            try:
                import comtypes

                comtypes.CoInitialize()
                com_init = True
            except Exception:
                pass
            from pycaw.pycaw import AudioUtilities

            spk = AudioUtilities.GetSpeakers()
            if spk is not None:
                speaker_name = str(getattr(spk, "FriendlyName", "") or "Default")
                ep = getattr(spk, "EndpointVolume", None)
                if ep is not None:
                    was_muted = bool(ep.GetMute())
                    master_before = round(float(ep.GetMasterVolumeLevelScalar()) * 100.0, 1)
                    if was_muted:
                        ep.SetMute(0, None)
                    if min_master_pct is not None:
                        target_scalar = max(0.0, min(1.0, float(min_master_pct) / 100.0))
                        if float(ep.GetMasterVolumeLevelScalar()) < target_scalar:
                            ep.SetMasterVolumeLevelScalar(target_scalar, None)
                    master_after = round(float(ep.GetMasterVolumeLevelScalar()) * 100.0, 1)

            for sess in AudioUtilities.GetAllSessions():
                proc = getattr(sess, "Process", None)
                pname = ""
                try:
                    pname = proc.name() if proc is not None else "system"
                except Exception:
                    pname = "app"
                low = pname.lower()
                if any(k in low for k in ("chrome", "msedge", "firefox", "electron", "python", "jarvis", "webview", "node")):
                    sv = getattr(sess, "SimpleAudioVolume", None)
                    if sv is not None:
                        cur_vol = float(sv.GetMasterVolume())
                        cur_mute = bool(sv.GetMute())
                        if cur_mute:
                            sv.SetMute(0, None)
                        if cur_vol < 0.95:
                            sv.SetMasterVolume(1.0, None)
                        if cur_mute or cur_vol < 0.95:
                            repaired_sessions.append(f"{pname} ({round(cur_vol * 100)}%{', muted' if cur_mute else ''} -> 100%)")
            return {
                "success": True,
                "speaker": speaker_name,
                "was_muted": was_muted,
                "master_volume_before_pct": master_before,
                "master_volume_after_pct": master_after,
                "repaired_sessions": repaired_sessions,
            }
        except Exception as exc:
            return {"success": False, "error": str(exc)}
        finally:
            if com_init:
                try:
                    import comtypes

                    comtypes.CoUninitialize()
                except Exception:
                    pass


audio_device_manager = AudioDeviceManager()
