#!/usr/bin/env python3
"""
Offline AI Avatar with Tkinter, Vosk STT, Hotword, Local LLM (llama-cpp), and pyttsx3 TTS.

What it does:
- Shows a friendly Tkinter avatar (blinks, listens, talks).
- Wake word now supports: "hi", "hello", "hey", plus "hey aryan", etc.
- After wake word, listens to your command/question.
- Also supports "hi <command>" in one breath (e.g., "hi open youtube").
- Opens websites/apps, remembers your name/college/hobbies.
- For general chat, uses a local LLM (llama-cpp-python) if available.
- Speaks responses via pyttsx3.
- Runs until you say "exit" or close the window.

Notes:
- Vosk model auto-downloads on first run to ./models (vosk-model-small-en-us-0.15).
- For chat, download a GGUF model and set LLAMA_MODEL_PATH below.
"""

import os
import re
import sys
import json
import time
import math
import queue
import threading
import platform
import urllib.request
import zipfile
import webbrowser
import random
from urllib.parse import quote

# GUI
import tkinter as tk
from tkinter import ttk

# Audio + STT
import sounddevice as sd
import vosk

# TTS
import pyttsx3

# Optional LLM (local) - safe import guard
Llama = None  # ensure the name exists no matter what
try:
    from llama_cpp import Llama as _Llama
    Llama = _Llama
except Exception:
    # llama-cpp-python not installed or failed to import; we'll run without chat mode
    pass


# -------------------------------
# Config
# -------------------------------
# Wake words: supports just "hi" (and "hello", "hey"), plus "hey aryan", etc.
WAKE_WORDS = [
    r"\bhi\b",
    r"\bhello\b",
    r"\bhey\b",
    r"\bhey\s+aryan\b",
    r"\bhi\s+aryan\b",
    r"\bok(?:ay)?\s+aryan\b",
]
WAKE_REGEX = re.compile("|".join(WAKE_WORDS), flags=re.IGNORECASE)

MEMORY_FILE = "avatar_memory.json"

# Vosk model (auto-download if missing)
VOSK_MODEL_URL = "https://alphacephei.com/vosk/models/vosk-model-small-en-us-0.15.zip"
VOSK_MODEL_DIR = os.path.join("models", "vosk-model-small-en-us-0.15")

# Local LLM model path (download a GGUF file and put it here)
# Example: TinyLlama-1.1B-Chat-v1.0.Q4_K_M.gguf (good for CPU)
LLAMA_MODEL_PATH = os.path.join("models", "TinyLlama-1.1B-Chat-v1.0.Q4_K_M.gguf")

# Web shortcuts
SITE_MAP = {
    "youtube": "https://www.youtube.com",
    "yt": "https://www.youtube.com",
    "instagram": "https://www.instagram.com",
    "insta": "https://www.instagram.com",
    "google": "https://www.google.com",
    "gmail": "https://mail.google.com",
    "maps": "https://maps.google.com",
    "calendar": "https://calendar.google.com",
    "whatsapp": "https://web.whatsapp.com",
    "facebook": "https://www.facebook.com",
    "twitter": "https://x.com",
    "x": "https://x.com",
    "reddit": "https://www.reddit.com",
    "github": "https://github.com",
    "stackoverflow": "https://stackoverflow.com",
    "news": "https://news.google.com",
    "wikipedia": "https://www.wikipedia.org",
}

# Local apps (optional, platform dependent)
LOCAL_APPS = {
    "Windows": {"notepad": "notepad", "calculator": "calc", "paint": "mspaint", "explorer": "explorer", "cmd": "start cmd"},
    "Darwin": {"textedit": 'open -a "TextEdit"', "calculator": 'open -a "Calculator"', "safari": 'open -a "Safari"', "notes": 'open -a "Notes"'},
    "Linux": {"gedit": "gedit", "calculator": "gnome-calculator", "terminal": "x-terminal-emulator", "nautilus": "nautilus"},
}


# -------------------------------
# Utilities: Memory (JSON)
# -------------------------------
def load_memory():
    if os.path.exists(MEMORY_FILE):
        try:
            with open(MEMORY_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
                data.setdefault("name", None)
                data.setdefault("college", None)
                data.setdefault("hobbies", [])
                return data
        except Exception:
            pass
    return {"name": None, "college": None, "hobbies": []}


def save_memory(mem):
    try:
        with open(MEMORY_FILE, "w", encoding="utf-8") as f:
            json.dump(mem, f, indent=2, ensure_ascii=False)
    except Exception as e:
        print(f"[WARN] Could not save memory: {e}")


# -------------------------------
# Tkinter Avatar GUI
# -------------------------------
class AvatarGUI:
    """
    Minimal animated avatar:
    - Idle: gentle blinking
    - Listening: pulsing halo ring
    - Speaking: mouth opens/closes
    - Shows status + partial/final transcript
    """
    def __init__(self):
        self.root = tk.Tk()
        self.root.title("AI Avatar (Offline) - Say 'Hi' to wake")
        self.root.geometry("420x560")
        self.root.resizable(False, False)

        self.canvas = tk.Canvas(self.root, width=400, height=380, bg="#111")
        self.canvas.pack(pady=10)

        # Labels
        self.status_var = tk.StringVar(value='Say "Hi" (or "Hey Aryan") to wake me.')
        self.transcript_var = tk.StringVar(value="")

        ttk.Label(self.root, textvariable=self.status_var, font=("Segoe UI", 12)).pack(pady=4)
        frame = ttk.Frame(self.root)
        frame.pack(fill="x", padx=10)
        ttk.Label(frame, text="Heard:", font=("Segoe UI", 10, "bold")).pack(anchor="w")
        self.transcript_lbl = ttk.Label(frame, textvariable=self.transcript_var, wraplength=380, font=("Segoe UI", 10))
        self.transcript_lbl.pack(anchor="w", pady=4)

        # Draw face elements
        self.center_x, self.center_y = 200, 190
        self.face_radius = 120
        # Halo for listening
        self.halo = self.canvas.create_oval(
            self.center_x - self.face_radius - 20,
            self.center_y - self.face_radius - 20,
            self.center_x + self.face_radius + 20,
            self.center_y + self.face_radius + 20,
            outline="#1db954", width=2, state="hidden"
        )
        # Head
        self.head = self.canvas.create_oval(
            self.center_x - self.face_radius,
            self.center_y - self.face_radius,
            self.center_x + self.face_radius,
            self.center_y + self.face_radius,
            fill="#222", outline="#555", width=3
        )
        # Eyes
        self.eye_w, self.eye_h = 22, 12
        ex = 45
        ey = -25
        self.left_eye = self.canvas.create_oval(
            self.center_x - ex - self.eye_w, self.center_y + ey - self.eye_h,
            self.center_x - ex + self.eye_w, self.center_y + ey + self.eye_h,
            fill="#ddd", outline=""
        )
        self.right_eye = self.canvas.create_oval(
            self.center_x + ex - self.eye_w, self.center_y + ey - self.eye_h,
            self.center_x + ex + self.eye_w, self.center_y + ey + self.eye_h,
            fill="#ddd", outline=""
        )

        # Mouth (rectangle that opens height)
        self.mouth_width = 60
        self.mouth_open = 3
        self.mouth = self.canvas.create_rectangle(
            self.center_x - self.mouth_width, self.center_y + 40,
            self.center_x + self.mouth_width, self.center_y + 40 + self.mouth_open,
            fill="#f25f5c", outline=""
        )

        # Animation state
        self.state = "idle"  # idle, listening, speaking
        self.talking = False
        self.listening_pulse = 0.0
        self.last_blink_time = time.time()
        self.blinking = False
        self.blink_progress = 0.0

        # Start animation loop
        self._animate()

    # Thread-safe UI updaters
    def set_status(self, text):
        self.root.after(0, lambda: self.status_var.set(text))

    def set_transcript(self, text):
        self.root.after(0, lambda: self.transcript_var.set(text))

    def set_state(self, state):
        self.state = state
        self._show_halo(state == "listening")

    def start_talking(self):
        self.talking = True
        self.set_state("speaking")

    def stop_talking(self):
        self.talking = False
        self.set_state("idle")
        # Close mouth
        self.canvas.coords(
            self.mouth,
            self.center_x - self.mouth_width, self.center_y + 40,
            self.center_x + self.mouth_width, self.center_y + 43,
        )

    def _show_halo(self, show):
        self.canvas.itemconfigure(self.halo, state=("normal" if show else "hidden"))

    def on_close(self, cb):
        self.root.protocol("WM_DELETE_WINDOW", cb)

    def mainloop(self):
        self.root.mainloop()

    def _animate(self):
        # Blink every 3-7 seconds
        now = time.time()
        if not self.blinking and now - self.last_blink_time > random.uniform(3.0, 7.0):
            self.blinking = True
            self.blink_progress = 0.0

        # Handle blinking
        if self.blinking:
            self.blink_progress += 0.12
            factor = math.sin(self.blink_progress * math.pi)
            h = max(2, int(self.eye_h * (1 - factor)))
            self._set_eye_height(h)
            if self.blink_progress >= 1.0:
                self.blinking = False
                self.last_blink_time = now
                self._set_eye_height(self.eye_h)

        # Listening pulse on halo
        if self.state == "listening":
            self.listening_pulse += 0.12
            scale = 1.0 + 0.05 * math.sin(self.listening_pulse * 2.0)
            r = int((self.face_radius + 20) * scale)
            self.canvas.coords(self.halo, self.center_x - r, self.center_y - r, self.center_x + r, self.center_y + r)

        # Talking mouth animation
        if self.talking:
            amp = 11  # max opening
            phase = time.time() * 12.0
            open_h = int(4 + (math.sin(phase) * 0.5 + 0.5) * amp)
            self.canvas.coords(
                self.mouth,
                self.center_x - self.mouth_width, self.center_y + 40,
                self.center_x + self.mouth_width, self.center_y + 40 + open_h,
            )

        self.canvas.after(50, self._animate)

    def _set_eye_height(self, h):
        ex = 45
        ey = -25
        # Left eye
        self.canvas.coords(
            self.left_eye,
            self.center_x - ex - self.eye_w, self.center_y + ey - h,
            self.center_x - ex + self.eye_w, self.center_y + ey + h,
        )
        # Right eye
        self.canvas.coords(
            self.right_eye,
            self.center_x + ex - self.eye_w, self.center_y + ey - h,
            self.center_x + ex + self.eye_w, self.center_y + ey + h,
        )


# -------------------------------
# Speech: Vosk + SoundDevice
# -------------------------------
def ensure_vosk_model():
    """
    Ensures the Vosk model is present. Downloads and extracts if missing.
    """
    if os.path.isdir(VOSK_MODEL_DIR):
        return VOSK_MODEL_DIR

    os.makedirs("models", exist_ok=True)
    zip_path = os.path.join("models", os.path.basename(VOSK_MODEL_URL))
    print("[INFO] Downloading Vosk model... This is a one-time setup.")
    try:
        urllib.request.urlretrieve(VOSK_MODEL_URL, zip_path)
        print("[INFO] Download complete. Extracting...")
        with zipfile.ZipFile(zip_path, "r") as zf:
            zf.extractall("models")
        os.remove(zip_path)
        print("[INFO] Vosk model ready.")
        return VOSK_MODEL_DIR
    except Exception as e:
        print(f"[ERROR] Failed to download Vosk model automatically: {e}")
        print("Manual download: https://alphacephei.com/vosk/models")
        print("Then unzip into ./models and set VOSK_MODEL_DIR accordingly.")
        return None


# -------------------------------
# Assistant Core
# -------------------------------
class Assistant:
    def __init__(self, gui: AvatarGUI):
        self.gui = gui
        self.memory = load_memory()
        self.running = True

        # TTS
        self.tts = pyttsx3.init()
        self.tts.setProperty("rate", 175)
        self.tts.setProperty("volume", 1.0)
        # Pick an English voice if available
        try:
            voices = self.tts.getProperty("voices")
            for v in voices:
                name = (v.name or "").lower()
                vid = (v.id or "").lower()
                if "en" in name or "english" in name or "en_" in vid:
                    self.tts.setProperty("voice", v.id)
                    break
        except Exception:
            pass

        # Vosk model
        model_dir = ensure_vosk_model()
        if not model_dir:
            raise RuntimeError("Vosk model not available. Please download manually.")
        self.vosk_model = vosk.Model(model_dir)

        # Sound input
        self.samplerate = 16000
        self.blocksize = 8000  # ~0.5 sec of audio at 16kHz
        self.channels = 1

        self.audio_queue = queue.Queue()
        self.stream = None

        # Hotword/command recognition
        self.state = "hotword"  # "hotword" or "command"
        self.rec = vosk.KaldiRecognizer(self.vosk_model, self.samplerate)
        self.rec.SetWords(False)

        # Command listening timeout
        self.command_timeout = 8.0
        self.last_speech_time = time.time()

        # LLM
        self.llm = None
        self.chat_history = []
        self._init_llm()

        # Greeting
        if self.memory.get("name"):
            self.gui.set_status(f'Hi {self.memory["name"]}! Say "Hi" (or "Hey Aryan") to wake me.')
        else:
            self.gui.set_status('Hello! Say "Hi" (or "Hey Aryan") to wake me.')

    # ------------- LLM -------------
    def _init_llm(self):
        LlamaClass = globals().get("Llama", None)
        if not LlamaClass:
            print("[WARN] llama-cpp-python not installed or failed to import. Chat mode disabled.")
            self.llm = None
            return

        if not os.path.isfile(LLAMA_MODEL_PATH):
            print(f"[WARN] LLM model file not found at {LLAMA_MODEL_PATH}.")
            print("Download a GGUF model (e.g., TinyLlama-1.1B-Chat-v1.0.Q4_K_M.gguf) and update LLAMA_MODEL_PATH.")
            self.llm = None
            return

        try:
            n_threads = max(2, os.cpu_count() or 4)
            print(f"[INFO] Loading LLM from {LLAMA_MODEL_PATH} (threads={n_threads})...")
            self.llm = LlamaClass(model_path=LLAMA_MODEL_PATH, n_ctx=2048, n_threads=n_threads, verbose=False)

            # System prompt with memory so the LLM knows your details
            sys_prompt = "You are Aryan, a helpful, concise voice assistant. Be friendly and clear. "
            if self.memory.get("name"):
                sys_prompt += f"User name: {self.memory['name']}. "
            if self.memory.get("college"):
                sys_prompt += f"User college: {self.memory['college']}. "
            if self.memory.get("hobbies"):
                sys_prompt += f"User hobbies: {', '.join(self.memory['hobbies'])}. "
            self.chat_history = [{"role": "system", "content": sys_prompt.strip()}]
        except Exception as e:
            print(f"[WARN] Failed to load LLM: {e}")
            self.llm = None

    def chat_reply(self, user_text: str) -> str:
        """Use local LLM to generate a reply. If LLM not available, provide a friendly fallback."""
        if not self.llm:
            return ("I’m in offline mode without a local language model set up. "
                    "Download a small GGUF model (e.g., TinyLlama-1.1B-Chat-v1.0.Q4_K_M.gguf), "
                    "put it in the models folder, and update LLAMA_MODEL_PATH in the script.")

        # Keep a short chat history
        self.chat_history.append({"role": "user", "content": user_text})
        self.chat_history = self.chat_history[-10:]

        try:
            result = self.llm.create_chat_completion(messages=self.chat_history, temperature=0.6, max_tokens=256)
            text = result["choices"][0]["message"]["content"].strip()
            self.chat_history.append({"role": "assistant", "content": text})
            return text
        except Exception as e:
            return f"Sorry, I had an issue generating a reply: {e}"

    # ------------- TTS -------------
    def speak(self, text: str):
        """Speak text via pyttsx3 and animate mouth while speaking."""
        print(f"AI: {text}")
        self.gui.set_status("Speaking...")
        self.gui.start_talking()
        try:
            self.tts.say(text)
            self.tts.runAndWait()
        except Exception as e:
            print(f"[WARN] TTS failed: {e}")
        finally:
            self.gui.stop_talking()
            self.gui.set_status('Say "Hi" (or "Hey Aryan") to wake me.')

    # ------------- Mic Stream -------------
    def _audio_callback(self, indata, frames, time_info, status):
        if status:
            pass
        self.audio_queue.put(bytes(indata))

    def start_stream(self):
        if self.stream is None:
            try:
                self.stream = sd.RawInputStream(
                    samplerate=self.samplerate,
                    blocksize=self.blocksize,
                    dtype="int16",
                    channels=self.channels,
                    callback=self._audio_callback,
                )
                self.stream.start()
            except Exception as e:
                print("[ERROR] Could not start microphone stream:", e)
                print("Tip: Check mic permissions in Windows Settings > Privacy > Microphone.")
                raise

    def stop_stream(self):
        if self.stream:
            try:
                self.stream.stop()
                self.stream.close()
            except Exception:
                pass
            self.stream = None

    # ------------- Command Handling -------------
    def is_exit_command(self, text: str) -> bool:
        return bool(re.search(r"\b(exit|quit|goodbye|bye|stop)\b", text))

    def handle_open_command(self, text: str) -> bool:
        # Search/Google
        m = re.search(r"\b(search for|google)\s+(.+)", text)
        if m:
            query = m.group(2).strip()
            url = "https://www.google.com/search?q=" + quote(query)
            webbrowser.open(url)
            self.speak(f"Searching Google for {query}.")
            return True

        # Open known sites or direct domain
        m = re.search(r"\b(open|launch|go to)\b\s+(.+)", text)
        if not m:
            return False
        target = m.group(2).strip()

        # Known sites
        for key, url in SITE_MAP.items():
            if key in target.replace(" the ", " "):
                webbrowser.open(url)
                self.speak(f"Opening {key}.")
                return True

        # Direct domain
        if "." in target and " " not in target:
            url = target if target.startswith("http") else "https://" + target
            webbrowser.open(url)
            self.speak(f"Opening {target}.")
            return True

        # Fallback search
        url = "https://www.google.com/search?q=" + quote(target)
        webbrowser.open(url)
        self.speak(f"Searching for {target}.")
        return True

    def handle_local_app_command(self, text: str) -> bool:
        m = re.search(r"\b(open|launch|start)\b\s+(.+)", text)
        if not m:
            return False
        app_name = m.group(2).strip().lower()

        system = platform.system()
        mapping = LOCAL_APPS.get(system, {})
        for key, command in mapping.items():
            if key in app_name:
                try:
                    if system == "Windows":
                        os.system(command)
                    else:
                        os.system(f"{command} &")
                    self.speak(f"Opening {key}.")
                    return True
                except Exception as e:
                    self.speak(f"Sorry, I couldn't open {key}. {e}")
                    return False
        return False

    def handle_memory_updates(self, text: str) -> bool:
        updated = []

        # Name
        m = re.search(r"\bmy name is\b\s+([a-zA-Z][a-zA-Z\s'\-]{1,40})", text)
        if m:
            self.memory["name"] = m.group(1).strip().title()
            updated.append("name")

        m = re.search(r"\bcall me\b\s+([a-zA-Z][a-zA-Z\s'\-]{1,40})", text)
        if m:
            self.memory["name"] = m.group(1).strip().title()
            updated.append("name")

        # College
        m = re.search(r"\b(my college is|i (?:study|studying) at|i go to|i'm at)\b\s+(.+)", text)
        if m:
            self.memory["college"] = m.group(2).strip().rstrip(".")
            updated.append("college")

        # Hobbies
        m = re.search(r"\bmy hobbies are\b\s+(.+)", text)
        if m:
            hobbies = [h.strip().lower() for h in re.split(r",| and ", m.group(1)) if h.strip()]
            self.memory["hobbies"] = sorted(list(set(hobbies)))
            updated.append("hobbies")

        m = re.search(r"\bmy hobby is\b\s+(.+)", text)
        if m:
            hobby = m.group(1).strip().lower()
            if hobby:
                self.memory.setdefault("hobbies", [])
                if hobby not in self.memory["hobbies"]:
                    self.memory["hobbies"].append(hobby)
                    self.memory["hobbies"] = sorted(self.memory["hobbies"])
                    updated.append("hobbies")

        # Generic remember
        m = re.search(r"\bremember that my (\w+)\s+(?:is|are)\s+(.+)", text)
        if m:
            key = m.group(1).lower()
            val = m.group(2).strip()
            if key == "name":
                self.memory["name"] = val.title()
                updated.append("name")
            elif key == "college":
                self.memory["college"] = val
                updated.append("college")
            elif key == "hobbies":
                hobbies = [h.strip().lower() for h in re.split(r",| and ", val) if h.strip()]
                self.memory["hobbies"] = sorted(list(set(hobbies)))
                updated.append("hobbies")

        if updated:
            save_memory(self.memory)
            parts = []
            if "name" in updated and self.memory.get("name"):
                parts.append(f"name as {self.memory['name']}")
            if "college" in updated and self.memory.get("college"):
                parts.append(f"college as {self.memory['college']}")
            if "hobbies" in updated and self.memory.get("hobbies"):
                parts.append("your hobbies")
            if parts:
                self.speak("Got it. I saved your " + " and ".join(parts) + ".")
            return True
        return False

    def handle_memory_queries(self, text: str) -> bool:
        # Name
        if re.search(r"\b(what is|what's)\s+my\s+name\b", text):
            if self.memory.get("name"):
                self.speak(f"Your name is {self.memory['name']}.")
            else:
                self.speak("I don't know your name yet. You can say 'my name is ...'.")
            return True

        # College
        if re.search(r"\b(what is|what's)\s+my\s+college\b", text) or \
           re.search(r"\bwhere do i study\b", text) or \
           re.search(r"\bwhich college\b", text):
            if self.memory.get("college"):
                self.speak(f"You study at {self.memory['college']}.")
            else:
                self.speak("I don't know your college yet. You can say 'my college is ...'.")
            return True

        # Hobbies
        if re.search(r"\b(what are|what're|tell me)\s+my\s+hobbies\b", text) or \
           re.search(r"\bwhat do i like to do\b", text):
            hobbies = self.memory.get("hobbies", [])
            if hobbies:
                self.speak(f"Your hobbies are {', '.join(hobbies)}.")
            else:
                self.speak("I don't know your hobbies yet. You can say 'my hobbies are ...'.")
            return True

        # Who am I?
        if re.search(r"\bwho am i\b", text):
            if self.memory.get("name"):
                self.speak(f"You are {self.memory['name']}.")
            else:
                self.speak("I don't know your name yet. You can say 'my name is ...'.")
            return True

        return False

    # ------------- Main Loop -------------
    def start(self):
        """Start mic stream and background thread."""
        self.start_stream()
        th = threading.Thread(target=self._loop, daemon=True)
        th.start()

    def stop(self):
        """Stop everything and close."""
        self.running = False
        self.stop_stream()
        try:
            self.tts.stop()
        except Exception:
            pass
        self.gui.root.after(100, self.gui.root.destroy)

    def _extract_after_wake(self, text: str) -> str:
        """Return any words after the wake phrase (e.g., 'hi open youtube' -> 'open youtube')."""
        m = WAKE_REGEX.search(text)
        if not m:
            return ""
        after = text[m.end():].strip(" ,.!?;:-")
        return after

    def _loop(self):
        """
        Assistant loop:
        - Hotword mode: watch partial/final results for wake words
        - Command mode: capture one utterance, then process
        """
        self.gui.set_state("idle")
        self.gui.set_transcript("")
        self.gui.set_status('Say "Hi" (or "Hey Aryan") to wake me.')

        rec_hot = vosk.KaldiRecognizer(self.vosk_model, self.samplerate)
        rec_hot.SetWords(False)
        rec_cmd = None

        while self.running:
            try:
                data = self.audio_queue.get(timeout=0.2)
            except queue.Empty:
                # Check command timeout
                if self.state == "command" and (time.time() - self.last_speech_time) > self.command_timeout:
                    self.speak("Going back to sleep.")
                    self.state = "hotword"
                    self.gui.set_state("idle")
                    self.gui.set_status('Say "Hi" (or "Hey Aryan") to wake me.')
                    rec_hot = vosk.KaldiRecognizer(self.vosk_model, self.samplerate)
                    rec_hot.SetWords(False)
                    rec_cmd = None
                continue

            if self.state == "hotword":
                if rec_hot.AcceptWaveform(data):
                    # Final chunk of a segment
                    try:
                        res = json.loads(rec_hot.Result())
                        text = (res.get("text") or "").strip()
                    except Exception:
                        text = ""
                    if text:
                        self.gui.set_transcript(text)
                        if WAKE_REGEX.search(text):
                            # If user said "hi <command>" in one breath, handle it right away
                            after = self._extract_after_wake(text)
                            if after:
                                self._process_text(after)
                                # Reset hotword recognizer to avoid stale state
                                rec_hot = vosk.KaldiRecognizer(self.vosk_model, self.samplerate)
                                rec_hot.SetWords(False)
                                self.gui.set_state("idle")
                                self.gui.set_status('Say "Hi" (or "Hey Aryan") to wake me.')
                            else:
                                self._enter_command_mode()
                                rec_cmd = vosk.KaldiRecognizer(self.vosk_model, self.samplerate)
                                rec_cmd.SetWords(False)
                else:
                    # Partial result: check for wake word early
                    try:
                        part = json.loads(rec_hot.PartialResult())
                        partial = (part.get("partial") or "").strip()
                    except Exception:
                        partial = ""
                    if partial:
                        self.gui.set_transcript(partial)
                        if WAKE_REGEX.search(partial):
                            self._enter_command_mode()
                            rec_cmd = vosk.KaldiRecognizer(self.vosk_model, self.samplerate)
                            rec_cmd.SetWords(False)

            elif self.state == "command":
                if rec_cmd is None:
                    rec_cmd = vosk.KaldiRecognizer(self.vosk_model, self.samplerate)
                    rec_cmd.SetWords(False)

                if rec_cmd.AcceptWaveform(data):
                    try:
                        res = json.loads(rec_cmd.Result())
                        text = (res.get("text") or "").strip()
                    except Exception:
                        text = ""
                    if text:
                        self.gui.set_transcript(text)
                        self._process_text(text)
                    else:
                        self.speak("I didn't catch that.")
                    # Go back to hotword mode
                    self.state = "hotword"
                    self.gui.set_state("idle")
                    self.gui.set_status('Say "Hi" (or "Hey Aryan") to wake me.')
                    rec_hot = vosk.KaldiRecognizer(self.vosk_model, self.samplerate)
                    rec_hot.SetWords(False)
                    rec_cmd = None
                else:
                    try:
                        part = json.loads(rec_cmd.PartialResult())
                        partial = (part.get("partial") or "").strip()
                    except Exception:
                        partial = ""
                    if partial:
                        self.last_speech_time = time.time()
                        self.gui.set_transcript(partial)

    def _enter_command_mode(self):
        self.state = "command"
        self.last_speech_time = time.time()
        self.gui.set_state("listening")
        self.gui.set_status("Listening...")

    def _process_text(self, text: str):
        """
        Decide what to do with recognized text.
        Priority:
        - Exit program
        - Memory updates
        - Memory queries
        - Open website/app
        - Chat (LLM)
        """
        # Exit
        if self.is_exit_command(text):
            self.speak("Goodbye!")
            self.stop()
            return

        # Memory updates
        if self.handle_memory_updates(text):
            return

        # Memory queries
        if self.handle_memory_queries(text):
            return

        # Open websites/apps
        if self.handle_open_command(text):
            return

        if self.handle_local_app_command(text):
            return

        # Fallback to chat mode (local LLM)
        reply = self.chat_reply(text)
        self.speak(reply)


# -------------------------------
# Main Entrypoint
# -------------------------------
def main():
    gui = AvatarGUI()
    assistant = Assistant(gui)

    def on_close():
        assistant.stop()

    gui.on_close(on_close)
    assistant.start()
    gui.mainloop()


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("\n[INFO] Exiting...")