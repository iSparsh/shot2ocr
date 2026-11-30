#!/usr/bin/env python3
"""Screenshot -> local vision model (llama-router) -> clipboard.

The screenshot is captured with a Wayland/X11 screenshot tool and streamed
straight into memory. It is never written to disk and never copied to the
clipboard (except for backends that can only hand off via the clipboard, which
``doctor`` reports explicitly). Only the model's transcription is copied.

Only the OCR text is written to stdout; progress and errors go to stderr.
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import re
import shutil
import subprocess
import sys
import tomllib
import urllib.error
import urllib.request
import webbrowser
from pathlib import Path
from typing import Any, Callable

CONFIG_VERSION = 1
DEFAULT_DOC_URL = "https://github.com/iSparsh/shot2ocr/blob/main/docs/llama-router.md"
DOC_TOPICS = ("llama-router",)

SYSTEM_PROMPT = """\
You are a precise OCR and transcription engine. Transcribe every piece of text visible in the image into plain UTF-8 text.

Rules:
- Preserve the reading order, paragraph breaks and line breaks of the original.
- Preserve Unicode exactly: accents, Greek letters, CJK characters, symbols and punctuation.
- Mathematics: write it as LaTeX. Use $...$ for inline math and $$...$$ for display math, with standard LaTeX commands such as \\frac, \\sqrt, \\sum, \\int, \\lim, \\begin{aligned} etc. Transcribe handwritten math into LaTeX too.
- Ordinary prose: output the words themselves, not LaTeX.
- Tables: keep them as readable plain text (or LaTeX math if they are mathematical).
- Never describe the image, translate it, summarise it, or correct its content.

Output ONLY the transcribed text. No preamble, no explanation, no markdown code fence, no chatting.
"""

USER_PROMPT = "Transcribe the text in this screenshot now. Return only the transcription."

DEFAULT_CONFIG: dict[str, Any] = {
    "config_version": CONFIG_VERSION,
    "base_url": "http://127.0.0.1:9931/v1",
    "api_key": "",
    "model": "LFM3-VL-2B-QAD-Q4_0",
    "screenshot_mode": "region",
    "screenshot_args": [],
    "copy_to_clipboard": True,
    "temperature": 0.0,
    "max_tokens": 8192,
    "timeout_seconds": 300,
    "system_prompt": SYSTEM_PROMPT,
    "user_prompt": USER_PROMPT,
}

# Future config migrations. Each entry is applied only with explicit user
# consent; the installer never applies them under --yes/-y.
Migration = dict[str, Any]
PENDING_MIGRATIONS: list[Migration] = []

PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
THINK_PATTERNS = (
    r"<think\b[^>]*>.*?</think\s*>",
    r"<thinking\b[^>]*>.*?</thinking\s*>",
    r"<reasoning\b[^>]*>.*?</reasoning\s*>",
)
SPECIAL_TOKEN_RE = re.compile(r"<\|[A-Za-z_][A-Za-z0-9_]*\|>")


class ToolError(Exception):
    """A user-facing error (printed to stderr, no traceback)."""


# Colour is for human-facing output only: progress, errors, doctor and docs.
# The transcribed text on stdout is never coloured, so piping stays exact.
BOLD, DIM, RED, GREEN, YELLOW, CYAN = "1", "2", "31", "32", "33", "36"


def use_color(stream: Any) -> bool:
    if os.environ.get("NO_COLOR") is not None or os.environ.get("TERM") == "dumb":
        return False
    if os.environ.get("FORCE_COLOR"):
        return True
    return bool(getattr(stream, "isatty", lambda: False)())


def paint(text: str, code: str, stream: Any = None) -> str:
    stream = stream if stream is not None else sys.stderr
    return f"\033[{code}m{text}\033[0m" if use_color(stream) else text


def cprint(text: str, code: str | None = None, stream: Any = None) -> None:
    stream = stream if stream is not None else sys.stdout
    print(paint(text, code, stream) if code else text, file=stream)


def log(message: str, quiet: bool = False) -> None:
    if not quiet:
        print(f"{paint('shot2ocr:', CYAN)} {message}", file=sys.stderr)


# --------------------------------------------------------------------------- #
# Config
# --------------------------------------------------------------------------- #

def default_config_path() -> Path:
    env = os.environ.get("SHOT2OCR_CONFIG")
    if env:
        return Path(env).expanduser()
    xdg = os.environ.get("XDG_CONFIG_HOME")
    base = Path(xdg).expanduser() if xdg else Path.home() / ".config"
    return base / "shot2ocr" / "config.toml"


def load_config(path: Path) -> dict[str, Any]:
    config = dict(DEFAULT_CONFIG)
    if path.is_file():
        try:
            with path.open("rb") as handle:
                loaded = tomllib.load(handle)
        except tomllib.TOMLDecodeError as exc:
            raise ToolError(f"invalid config file {path}: {exc}") from exc
        unknown = set(loaded) - set(DEFAULT_CONFIG)
        if unknown:
            log(f"ignoring unknown config keys in {path}: {', '.join(sorted(unknown))}")
        config.update({k: v for k, v in loaded.items() if k in DEFAULT_CONFIG})
    return config


def pending_migrations(config: dict[str, Any]) -> list[Migration]:
    current = int(config.get("config_version", 0) or 0)
    return [m for m in PENDING_MIGRATIONS if int(m["from"]) <= current < int(m["to"])]


def migration_notice(migrations: list[Migration]) -> str:
    lines = ["Config behavior changed; shot2ocr did NOT modify your config file."]
    for migration in migrations:
        lines.append(f"  v{migration['from']} -> v{migration['to']}: {migration['summary']}")
        for line in migration.get("diff", "").splitlines():
            lines.append(f"    {line}")
    lines.append("Run `shot2ocr doctor` for details, or confirm the migration interactively.")
    return "\n".join(lines)


def apply_migrations(path: Path, config: dict[str, Any], migrations: list[Migration]) -> None:
    if not migrations:
        return
    backup = path.with_suffix(path.suffix + ".bak")
    shutil.copyfile(path, backup)
    for migration in migrations:
        apply: Callable[[dict[str, Any]], None] | None = migration.get("apply")
        if apply:
            apply(config)
        config["config_version"] = migration["to"]
    lines = []
    for key, value in config.items():
        if isinstance(value, str):
            rendered = json.dumps(value)
        elif isinstance(value, bool):
            rendered = "true" if value else "false"
        elif isinstance(value, (list, dict)):
            rendered = json.dumps(value)
        else:
            rendered = str(value)
        lines.append(f"{key} = {rendered}")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    log(f"migrated {path} (backup: {backup})")


# --------------------------------------------------------------------------- #
# Screenshot backends. Order matters: first usable provider wins.
# --------------------------------------------------------------------------- #

def _run(command: list[str], data: bytes | None = None) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run(command, input=data, stdout=subprocess.PIPE, stderr=subprocess.PIPE)


def _dms(mode: str, extra: list[str]) -> bytes:
    command = [
        "dms", "screenshot", mode,
        "--stdout", "--no-file", "--no-clipboard", "--no-notify", "-f", "png",
        *extra,
    ]
    try:
        result = _run(command)
    except FileNotFoundError as exc:
        raise ToolError("`dms` not found") from exc
    if result.returncode != 0:
        detail = result.stderr.decode("utf-8", "replace").strip()
        raise ToolError(f"screenshot failed: {detail or 'exit code ' + str(result.returncode)}")
    return result.stdout


def _grim(mode: str) -> bytes:
    geometry: str | None = None
    output: str | None = None
    if mode in ("region", "window"):
        selection = _run(["slurp"])
        if selection.returncode != 0 or not selection.stdout.strip():
            raise ToolError("region selection cancelled")
        geometry = selection.stdout.decode("utf-8", "replace").strip()
    elif mode == "output":
        selection = _run(["slurp", "-o", "-f", "%o"])
        if selection.returncode != 0 or not selection.stdout.strip():
            raise ToolError("output selection cancelled")
        output = selection.stdout.decode("utf-8", "replace").strip()
    elif mode == "last":
        raise ToolError("grim has no `last` mode; use region/window/full/output/all")

    command = ["grim"]
    if geometry:
        command += ["-g", geometry]
    if output:
        command += ["-o", output]
    command.append("-")
    result = _run(command)
    if result.returncode != 0:
        detail = result.stderr.decode("utf-8", "replace").strip()
        raise ToolError(f"grim failed: {detail or 'exit code ' + str(result.returncode)}")
    return result.stdout


def _scrot(mode: str) -> bytes:
    command = ["scrot"]
    if mode == "region":
        command.append("-s")
    elif mode == "window":
        command.append("-u")
    command.append("-")  # stdout (scrot >= 1.7 / 2.x with -F -)
    result = _run(command)
    if result.returncode != 0 or not result.stdout.startswith(PNG_MAGIC):
        detail = result.stderr.decode("utf-8", "replace").strip()
        raise ToolError(
            f"scrot could not stream to stdout: {detail or 'empty output'}. "
            "Try dms, grim or maim instead."
        )
    return result.stdout


def _maim(mode: str) -> bytes:
    command = ["maim"]
    if mode == "region":
        command.append("-s")  # uses slop
    result = _run(command)
    if result.returncode != 0 or not result.stdout.startswith(PNG_MAGIC):
        detail = result.stderr.decode("utf-8", "replace").strip()
        raise ToolError(f"maim failed: {detail or 'empty output'}")
    return result.stdout


def _clipboard_image() -> bytes:
    readers = (
        ["wl-paste", "--no-newline", "--type", "image/png"],
        ["wl-paste", "-t", "image/png"],
        ["xclip", "-selection", "clipboard", "-t", "image/png", "-o"],
    )
    for command in readers:
        if shutil.which(command[0]):
            result = _run(command)
            if result.returncode == 0 and result.stdout.startswith(PNG_MAGIC):
                return result.stdout
    raise ToolError("cannot read the image back from the clipboard (install wl-clipboard or xclip)")


def _gnome(mode: str) -> bytes:
    command = ["gnome-screenshot", "-c"]
    if mode == "region":
        command.append("-a")
    elif mode == "window":
        command.append("-w")
    result = _run(command)
    if result.returncode != 0:
        detail = result.stderr.decode("utf-8", "replace").strip()
        raise ToolError(f"gnome-screenshot failed: {detail or 'exit code ' + str(result.returncode)}")
    return _clipboard_image()


def _spectacle(mode: str) -> bytes:
    command = ["spectacle", "-b", "-n", "-c"]
    if mode == "region":
        command.append("-r")
    elif mode in ("window", "last"):
        command.append("-a")
    result = _run(command)
    if result.returncode != 0:
        detail = result.stderr.decode("utf-8", "replace").strip()
        raise ToolError(f"spectacle failed: {detail or 'exit code ' + str(result.returncode)}")
    return _clipboard_image()


PROVIDERS: list[dict[str, Any]] = [
    {"name": "dms", "binaries": ["dms"], "modes": set(),
     "transport": "stdout", "capture": _dms},
    {"name": "grim+slurp", "binaries": ["grim", "slurp"], "modes": set(),
     "transport": "stdout", "capture": _grim},
    {"name": "grim", "binaries": ["grim"], "modes": {"full", "all"},
     "transport": "stdout", "capture": _grim},
    {"name": "gnome-screenshot", "binaries": ["gnome-screenshot"], "modes": set(),
     "transport": "clipboard", "capture": _gnome},
    {"name": "spectacle", "binaries": ["spectacle"], "modes": set(),
     "transport": "clipboard", "capture": _spectacle},
    {"name": "scrot", "binaries": ["scrot"], "modes": set(),
     "transport": "stdout", "capture": _scrot},
    {"name": "maim", "binaries": ["maim"], "modes": set(),
     "transport": "stdout", "capture": _maim},
]


def available(provider: dict[str, Any]) -> bool:
    return all(shutil.which(binary) for binary in provider["binaries"])


def capture_screenshot(mode: str, extra_args: list[str]) -> bytes:
    attempted: list[str] = []
    for provider in PROVIDERS:
        if not available(provider):
            continue
        if provider["modes"] and mode not in provider["modes"]:
            continue
        attempted.append(provider["name"])
        try:
            image = provider["capture"](mode, extra_args) if provider["binaries"] == ["dms"] else provider["capture"](mode)
        except ToolError as exc:
            log(f"{provider['name']}: {exc}")
            continue
        if not image.startswith(PNG_MAGIC) or len(image) < 128:
            log(f"{provider['name']}: no usable image captured")
            continue
        log(f"captured via {provider['name']} ({provider['transport']})")
        return image
    raise ToolError(
        f"no screenshot backend succeeded for mode {mode!r} "
        f"(tried: {', '.join(attempted) if attempted else 'none installed'}). "
        "Install dms, grim+slurp, gnome-screenshot, spectacle, scrot or maim."
    )


# --------------------------------------------------------------------------- #
# Router + OCR
# --------------------------------------------------------------------------- #

def image_data_url(data: bytes) -> str:
    if data.startswith(PNG_MAGIC):
        mime = "image/png"
    elif data.startswith(b"\xff\xd8\xff"):
        mime = "image/jpeg"
    elif data.startswith(b"RIFF") and data[8:12] == b"WEBP":
        mime = "image/webp"
    else:
        raise ToolError("unsupported image format (expected PNG, JPEG or WebP)")
    return f"data:{mime};base64,{base64.b64encode(data).decode('ascii')}"


def list_models(base_url: str, timeout: float, api_key: str) -> None:
    url = base_url.rstrip("/") + "/models"
    headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
    request = urllib.request.Request(url, headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            payload = json.load(response)
    except (urllib.error.URLError, OSError) as exc:
        raise ToolError(f"cannot reach {url}: {exc}") from exc
    for item in payload.get("data", []):
        print(item.get("id", ""))


def request_transcription(config: dict[str, Any], data_url: str) -> str:
    url = config["base_url"].rstrip("/") + "/chat/completions"
    body = {
        "model": config["model"],
        "messages": [
            {"role": "system", "content": config["system_prompt"]},
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": config["user_prompt"]},
                    {"type": "image_url", "image_url": {"url": data_url}},
                ],
            },
        ],
        "temperature": config["temperature"],
        "max_tokens": config["max_tokens"],
        "stream": False,
    }
    headers = {"Content-Type": "application/json"}
    if config.get("api_key"):
        headers["Authorization"] = f"Bearer {config['api_key']}"
    request = urllib.request.Request(
        url, data=json.dumps(body).encode("utf-8"), headers=headers, method="POST"
    )
    try:
        with urllib.request.urlopen(request, timeout=config["timeout_seconds"]) as response:
            payload = json.load(response)
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", "replace").strip()
        hint = ""
        if exc.code == 404:
            hint = " Run `shot2ocr --list-models` to see valid model IDs."
        raise ToolError(f"model request failed ({exc.code}): {detail[:600]}{hint}") from exc
    except (urllib.error.URLError, OSError) as exc:
        raise ToolError(f"cannot reach {url}: {exc}") from exc

    choices = payload.get("choices") or []
    if not choices:
        raise ToolError(f"model returned no choices: {str(payload)[:600]}")
    content = choices[0].get("message", {}).get("content", "")
    if isinstance(content, list):
        content = "".join(
            part.get("text", "") if isinstance(part, dict) else str(part)
            for part in content
        )
    if not isinstance(content, str):
        raise ToolError("model returned a non-text response")
    return content


def clean_output(text: str) -> str:
    for pattern in THINK_PATTERNS:
        text = re.sub(pattern, "", text, flags=re.IGNORECASE | re.DOTALL)
    text = re.sub(
        r"<(?:think|thinking|reasoning)\b[^>]*>.*\Z", "", text,
        flags=re.IGNORECASE | re.DOTALL,
    )
    text = re.sub(
        r"<\|(?:im_start|start)\|>\s*(?:assistant|system|user)\s*(?:<\|message\|>)?\s*\n?",
        "", text, flags=re.IGNORECASE,
    )
    text = SPECIAL_TOKEN_RE.sub("", text)
    lines = text.splitlines()
    if len(lines) >= 2 and lines[0].lstrip().startswith("```") and lines[-1].strip() == "```":
        text = "\n".join(lines[1:-1])
    return text.strip()


def copy_to_clipboard(text: str) -> str:
    for name, command in (
        ("dms clipboard copy", ["dms", "clipboard", "copy"]),
        ("wl-copy", ["wl-copy"]),
        ("xclip", ["xclip", "-selection", "clipboard"]),
        ("xsel", ["xsel", "--clipboard", "--input"]),
    ):
        if shutil.which(command[0]):
            result = subprocess.run(
                command, input=text.encode("utf-8"),
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
            if result.returncode == 0:
                return name
    raise ToolError("no clipboard tool found (install DMS, wl-clipboard, xclip or xsel)")


# --------------------------------------------------------------------------- #
# Doctor / docs
# --------------------------------------------------------------------------- #

def doc_url() -> str:
    return os.environ.get("SHOT2OCR_DOC_URL", DEFAULT_DOC_URL)


def router_status(config: dict[str, Any]) -> tuple[str, list[str], str]:
    url = config["base_url"].rstrip("/") + "/models"
    headers = {"Authorization": f"Bearer {config['api_key']}"} if config.get("api_key") else {}
    try:
        request = urllib.request.Request(url, headers=headers)
        with urllib.request.urlopen(request, timeout=min(float(config["timeout_seconds"]), 3)) as response:
            payload = json.load(response)
        return "reachable", [item.get("id", "") for item in payload.get("data", [])], url
    except (urllib.error.URLError, OSError, ValueError) as exc:
        return "unreachable", [], f"{url} ({exc})"


def doctor(config_path: Path, config: dict[str, Any]) -> None:
    out = sys.stdout
    cprint("shot2ocr doctor", BOLD, out)
    found = "[found]" if config_path.is_file() else "[missing - defaults in use]"
    cprint(f"  config: {config_path} {paint(found, GREEN if config_path.is_file() else YELLOW, out)}", None, out)
    cprint(f"  config version: {config.get('config_version', 0)} (tool expects {CONFIG_VERSION})", None, out)
    for migration in pending_migrations(config):
        cprint(f"  config migration pending: {migration['summary']}", YELLOW, out)

    cprint("", None, out)
    cprint("Screenshot backends:", BOLD + ";" + CYAN, out)
    for provider in PROVIDERS:
        present = available(provider)
        modes = "all modes" if not provider["modes"] else ", ".join(sorted(provider["modes"]))
        note = f" ({provider['transport']} transport)" if provider["transport"] == "clipboard" else ""
        mark = paint("OK", GREEN, out) if present else paint("--", RED, out)
        cprint(f"  [{mark}] {provider['name']:<18} {modes}{note}", None, out)
    if not any(available(p) for p in PROVIDERS):
        cprint("  !! No screenshot backend found. Install dms, grim+slurp, or another tool above.", RED, out)

    cprint("", None, out)
    cprint("Clipboard tools (for the transcription text):", BOLD + ";" + CYAN, out)
    for command in ("dms clipboard copy", "wl-copy", "xclip", "xsel"):
        name = command.split()[0]
        mark = paint("OK", GREEN, out) if shutil.which(name) else paint("--", RED, out)
        cprint(f"  [{mark}] {command}", None, out)
    if not any(shutil.which(c) for c in ("dms", "wl-copy", "xclip", "xsel")):
        cprint("  !! No clipboard writer. Text will be printed to stdout instead.", YELLOW, out)

    cprint("", None, out)
    cprint("llama-router:", BOLD + ";" + CYAN, out)
    state, models, url = router_status(config)
    current = paint(state, GREEN if state == "reachable" else RED, out)
    detail = f" ({len(models)} model(s))" if state == "reachable" else ""
    cprint(f"  endpoint {url}: {current}{detail}", None, out)
    try:
        result = _run(["systemctl", "--user", "is-active", "llama-router.service"])
        service = result.stdout.decode("utf-8", "replace").strip() or "inactive"
    except FileNotFoundError:
        service = "systemctl unavailable"
    cprint(f"  user service llama-router.service: {service}", None, out)
    cprint(f"  llama binary: {shutil.which('llama') or shutil.which('llama-server') or 'not found'}", None, out)
    if state != "reachable":
        cprint("  !! OCR will fail until a llama.cpp-compatible server with a vision model is running.", RED, out)
        cprint(f"  !! Setup guide: {paint(doc_url(), CYAN, out)}", None, out)
        cprint("  !! Read it locally with: shot2ocr docs llama-router", None, out)

    cprint("", None, out)
    cprint("Proposed keybinding command:", BOLD + ";" + CYAN, out)
    cprint(f"  {paint(os.environ.get('SHOT2OCR_WRAPPER', 'shot2ocr'), GREEN, out)}", None, out)


def show_docs(topic: str, open_browser: bool) -> None:
    if topic not in DOC_TOPICS:
        raise ToolError(f"unknown doc topic {topic!r}; available: {', '.join(DOC_TOPICS)}")
    url = doc_url()
    out = sys.stdout
    cprint(f"llama-router setup guide: {paint(url, CYAN, out)}", None, out)
    installed = os.environ.get("SHOT2OCR_DATA_DIR")
    if installed:
        local = Path(installed) / "docs" / f"{topic}.md"
        if local.is_file():
            cprint(f"offline copy: {paint(str(local), DIM, out)}", None, out)
    if open_browser:
        try:
            webbrowser.open(url)
            cprint("Opened in your browser (if a browser is available).", GREEN, out)
        except Exception as exc:  # pragma: no cover - depends on desktop
            raise ToolError(f"could not open browser: {exc}") from exc


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #

def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="shot2ocr",
        description="OCR a screenshot with a local vision model via llama-router and copy the text."
    )
    parser.add_argument("--config", type=Path, default=default_config_path(),
                        help="config file (default: XDG config dir)")
    parser.add_argument("-m", "--model", help="override the model from config")
    parser.add_argument("--mode", help="override the screenshot mode (region/window/full/...)")
    parser.add_argument("--image", type=Path,
                        help="transcribe an existing image instead of capturing (for testing)")
    parser.add_argument("--no-clipboard", action="store_true",
                        help="print the text instead of copying it to the clipboard")
    parser.add_argument("--list-models", action="store_true",
                        help="print model IDs available on the router and exit")
    parser.add_argument("--doctor", action="store_true",
                        help="report dependencies and capabilities, then exit")
    parser.add_argument("--migration-check", action="store_true",
                        help=argparse.SUPPRESS)
    parser.add_argument("--migration-apply", action="store_true",
                        help=argparse.SUPPRESS)
    parser.add_argument("-q", "--quiet", action="store_true", help="suppress progress on stderr")
    return parser


def main() -> int:
    argv = sys.argv[1:]
    if argv and argv[0] == "docs":
        argv.pop(0)
        open_browser = "--open" in argv
        topic = next((item for item in argv if item != "--open"), "llama-router")
        try:
            show_docs(topic, open_browser)
        except ToolError as exc:
            print(f"{paint('shot2ocr:', RED)} {exc}", file=sys.stderr)
            return 1
        return 0
    if argv and argv[0] in ("update", "uninstall"):
        print(f"shot2ocr: run `shot2ocr {argv[0]}` via the installed launcher", file=sys.stderr)
        return 1
    if argv and argv[0] == "doctor":
        argv.pop(0)
        argv.append("--doctor")

    args = build_parser().parse_args(argv)

    try:
        config = load_config(args.config)
        migrations = pending_migrations(config)
        if migrations and not args.migration_check and not args.migration_apply:
            log(paint(migration_notice(migrations), YELLOW))

        if args.migration_check:
            if not migrations:
                return 1
            for migration in migrations:
                print(f"{migration['from']}->{migration['to']}: {migration['summary']}")
                print(migration.get("diff", ""))
            return 0
        if args.migration_apply:
            apply_migrations(args.config, config, migrations)
            return 0

        if args.doctor:
            doctor(args.config, config)
            return 0
        if args.model:
            config["model"] = args.model
        if args.mode:
            config["screenshot_mode"] = args.mode

        if args.list_models:
            list_models(config["base_url"], config["timeout_seconds"], config.get("api_key", ""))
            return 0

        if args.image:
            image = args.image.read_bytes()
        else:
            log(f"capturing {config['screenshot_mode']} screenshot (in memory only)", args.quiet)
            image = capture_screenshot(config["screenshot_mode"], config.get("screenshot_args", []))

        log(f"calling {config['model']} via {config['base_url']}", args.quiet)
        raw = request_transcription(config, image_data_url(image))
        text = clean_output(raw)
        if not text:
            raise ToolError("model returned empty text")

        if config["copy_to_clipboard"] and not args.no_clipboard:
            try:
                tool = copy_to_clipboard(text)
                log(f"copied {len(text)} characters to clipboard via {tool}", args.quiet)
            except ToolError as exc:
                log(f"{exc}; printing text instead", args.quiet)
        print(text)
        return 0
    except ToolError as exc:
        print(f"{paint('shot2ocr:', RED)} {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
