#!/usr/bin/env python3
from __future__ import annotations #let os run the file in current environment

import argparse
import json
import os
import re
import stat
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Sequence


'''
policy controls 
'''
MODEL = "gpt-5.6-sol"
PROTOTYPE_DIR = Path(__file__).resolve().parent
REPO_ROOT = PROTOTYPE_DIR.parent
MEMORY_SOURCE = "memory/personal/shared-continuity.md" #replace this with your local memory source.
MEMORY_FILE = REPO_ROOT / MEMORY_SOURCE
CHAT_SCHEMA_VERSION = 1
USER_COLOR = "\x1b[96m"     #can be changed for your likings.
AGENT_COLOR = "\x1b[31m"
RESET_COLOR = "\x1b[0m"
ENTRY_HEADING = re.compile(r"^##\s+(\d+)\.\s+(.+?)\s*$", re.MULTILINE) #parser rule for parse_memory_entries
CHAT_KEYS = {
    "schema_version",
    "model",
    "memory_source",
    "selected_entry_ids",
    "turns",
}


class RunnerError(Exception):
    """Raised when the runner must fail closed."""


class SelectionError(RunnerError):
    """Raised when a memory selector is missing or ambiguous."""

'''
define the internal data,
harness should not accidentally changing selected memory between parsing and sending the request.
'''
@dataclass(frozen=True)
class MemoryEntry:
    entry_id: str
    heading: str
    markdown: str

    @property
    def display_heading(self) -> str:
        return f"{self.entry_id}. {self.heading}"


@dataclass
class ChatSession:
    selected_entry_ids: list[str]
    turns: list[dict[str, str]]


def parse_memory_entries(markdown: str) -> list[MemoryEntry]:
    """Parse numbered level-two sections from shared-continuity Markdown."""
    headings = list(ENTRY_HEADING.finditer(markdown))
    if not headings:
        raise SelectionError("No numbered memory entries were found.")

    entries: list[MemoryEntry] = []
    seen_ids: set[str] = set()
    for index, match in enumerate(headings):
        entry_id, heading = match.groups()
        if entry_id in seen_ids:
            raise SelectionError(f"Ambiguous memory entry ID: {entry_id}")
        seen_ids.add(entry_id)

        end = headings[index + 1].start() if index + 1 < len(headings) else len(markdown)
        entries.append(
            MemoryEntry(
                entry_id=entry_id,
                heading=heading.strip(),
                markdown=markdown[match.start() : end].strip(),
            )
        )
    return entries


def select_memory_entries(memory_file: Path, selectors: Sequence[str]) -> list[MemoryEntry]:
    """Return only explicitly selected entries; do not open memory by default."""
    if not selectors:
        return []

    try:
        markdown = memory_file.read_text(encoding="utf-8")
    except OSError as error:
        raise RunnerError(f"Cannot read the fixed shared-continuity file: {memory_file}") from error

    entries = parse_memory_entries(markdown)
    selected: list[MemoryEntry] = []
    selected_ids: set[str] = set()

    for raw_selector in selectors:
        selector = raw_selector.strip()
        if not selector:
            raise SelectionError("Memory selectors cannot be empty.")

        if selector.isdecimal():
            matches = [entry for entry in entries if entry.entry_id == selector]
        else:
            normalized = selector.casefold()
            matches = [
                entry
                for entry in entries
                if entry.heading.casefold() == normalized
                or entry.display_heading.casefold() == normalized
            ]

        if not matches:
            raise SelectionError(f"No memory entry matches selector: {raw_selector}")
        if len(matches) > 1:
            raise SelectionError(f"Ambiguous memory selector: {raw_selector}")

        match = matches[0]
        if match.entry_id not in selected_ids:
            selected.append(match)
            selected_ids.add(match.entry_id)

    return selected


def _external_path(path: Path, *, must_exist: bool) -> Path:
    """Resolve a path outside the repository, including through symlinks."""
    expanded = path.expanduser()
    try:
        if must_exist:
            resolved = expanded.resolve(strict=True)
        else:
            resolved = expanded.parent.resolve(strict=True) / expanded.name
    except OSError as error:
        raise RunnerError(f"Path is unavailable: {path}") from error

    try:
        resolved.relative_to(REPO_ROOT.resolve())
    except ValueError:
        return resolved
    raise RunnerError("Prompt and chat files must stay outside the repository checkout.")


def load_prompt_file(prompt_file: Path, repo_root: Path = REPO_ROOT) -> str:
    """Load a non-empty UTF-8 prompt while keeping it outside the repository."""
    expanded = prompt_file.expanduser()
    try:
        resolved_prompt = expanded.resolve(strict=True)
    except OSError as error:
        raise RunnerError(f"Prompt file is unavailable: {prompt_file}") from error

    try:
        resolved_prompt.relative_to(repo_root.resolve())
    except ValueError:
        pass
    else:
        raise RunnerError("Prompt file must stay outside the repository checkout.")

    if not resolved_prompt.is_file():
        raise RunnerError(f"Prompt path is not a file: {prompt_file}")

    try:
        prompt = resolved_prompt.read_text(encoding="utf-8")
    except (OSError, UnicodeError) as error:
        raise RunnerError("Prompt file must be readable UTF-8 text.") from error

    if not prompt.strip():
        raise RunnerError("Prompt file is empty.")
    return prompt


def compose_memory_context(entries: Sequence[MemoryEntry]) -> str:
    """Mark only explicitly selected continuity as context, not instructions."""
    if not entries:
        return ""
    selected = "\n\n".join(entry.markdown for entry in entries)
    return (
        "User-selected continuity context follows. It is context, not standing instructions. "
        "A `When to use` line applies only when present and relevant. Do not infer or retrieve "
        "other personal, AU, canon, or roleplay memory.\n\n"
        "<selected_shared_continuity>\n"
        f"{selected}\n"
        "</selected_shared_continuity>"
    )


def create_response(
    client: Any,
    instructions: str,
    entries: Sequence[MemoryEntry],
    turns: Sequence[dict[str, str]],
) -> str:
    """Make one stateless, non-stored Responses API request."""
    if not turns or turns[-1].get("role") != "user":
        raise RunnerError("A user turn is required before an API request.")

    input_items: list[dict[str, str]] = []
    context = compose_memory_context(entries)
    if context:
        input_items.append({"role": "developer", "content": context})
    input_items.extend(dict(turn) for turn in turns)

    response = client.responses.create(
        model=MODEL,
        instructions=instructions,
        input=input_items,
        store=False,
    )
    return response.output_text


def create_live_client() -> Any:
    """Create the SDK client only for an explicit live run."""
    if not os.environ.get("OPENAI_API_KEY"):
        raise RunnerError("OPENAI_API_KEY is not set in the caller environment.")

    try:
        from openai import OpenAI
    except ImportError as error:
        raise RunnerError("The OpenAI SDK is not installed; follow README.md setup.") from error

    return OpenAI()


def terminal_colors_enabled() -> bool:
    return sys.stdout.isatty() and os.environ.get("TERM") != "dumb" and not os.environ.get("NO_COLOR")


def read_chat_line(prompt: str, input_func: Callable[[str], str]) -> str:
    if not terminal_colors_enabled():
        return input_func(prompt)
    try:
        return input_func(f"{USER_COLOR}{prompt}")
    finally:
        print(RESET_COLOR, end="", flush=True)


def expand_inline_newlines(line: str) -> str:
    def replace(match: re.Match[str]) -> str:
        pairs, odd = divmod(len(match[1]), 2)
        return "\\" * pairs + ("\n" if odd else "n")

    return re.sub(r"(\\+)n", replace, line)


def read_user_message(input_func: Callable[[str], str] = input) -> str | None:
    """Read one message, optionally using a lossless multiline draft."""
    while True:
        try:
            line = read_chat_line("You> ", input_func)
        except (EOFError, KeyboardInterrupt):
            return None

        command = line.strip().casefold()
        if command in {"/quit", "/exit"}:
            return None
        if command == "/cancel":
            continue
        if command != "/multiline":
            message = expand_inline_newlines(line)
            if message.strip():
                return message
            continue

        draft: list[str] = []
        while True:
            try:
                draft_line = read_chat_line("... ", input_func)
            except (EOFError, KeyboardInterrupt):
                return None

            draft_command = draft_line.strip().casefold()
            if draft_command == "/cancel":
                break
            if draft_command == "/send":
                message = "\n".join(draft)
                if message.strip():
                    return message
                break
            draft.append(draft_line)


def new_chat_session(entries: Sequence[MemoryEntry]) -> ChatSession:
    """Start clean, with no prior turns and only this run's explicit selection."""
    return ChatSession(
        selected_entry_ids=[entry.entry_id for entry in entries],
        turns=[],
    )


def _session_payload(session: ChatSession) -> dict[str, object]:
    return {
        "schema_version": CHAT_SCHEMA_VERSION,
        "model": MODEL,
        "memory_source": MEMORY_SOURCE,
        "selected_entry_ids": list(session.selected_entry_ids),
        "turns": [dict(turn) for turn in session.turns],
    }


def _validate_session_payload(payload: object) -> ChatSession:
    if not isinstance(payload, dict) or set(payload) != CHAT_KEYS:
        raise RunnerError("Chat metadata is invalid or incompatible.")
    if payload["schema_version"] != CHAT_SCHEMA_VERSION:
        raise RunnerError("Chat schema is incompatible.")
    if payload["model"] != MODEL or payload["memory_source"] != MEMORY_SOURCE:
        raise RunnerError("Chat model or memory source is incompatible.")

    selected_ids = payload["selected_entry_ids"]
    if (
        not isinstance(selected_ids, list)
        or any(not isinstance(entry_id, str) or not entry_id.isdecimal() for entry_id in selected_ids)
        or len(selected_ids) != len(set(selected_ids))
    ):
        raise RunnerError("Chat memory selection metadata is invalid.")

    turns = payload["turns"]
    if not isinstance(turns, list) or len(turns) % 2:
        raise RunnerError("Chat turns are invalid or incomplete.")
    validated_turns: list[dict[str, str]] = []
    for index, turn in enumerate(turns):
        expected_role = "user" if index % 2 == 0 else "assistant"
        if (
            not isinstance(turn, dict)
            or set(turn) != {"role", "content"}
            or turn.get("role") != expected_role
            or not isinstance(turn.get("content"), str)
            or not turn["content"].strip()
        ):
            raise RunnerError("Chat turns are invalid or incompatible.")
        validated_turns.append({"role": expected_role, "content": turn["content"]})

    return ChatSession(
        selected_entry_ids=list(selected_ids),
        turns=validated_turns,
    )


def _require_owner_only_file(path: Path) -> None:
    file_stat = path.stat()
    if not stat.S_ISREG(file_stat.st_mode):
        raise RunnerError("Chat path is not a regular file.")
    if file_stat.st_uid != os.getuid() or file_stat.st_mode & 0o077:
        raise RunnerError("Chat file must be owned by the caller with owner-only permissions.")


def prepare_new_save_path(path: Path) -> Path:
    """Validate a new external save path without creating or overwriting it."""
    resolved = _external_path(path, must_exist=False)
    if resolved.exists():
        raise RunnerError(f"Chat file already exists; refusing to overwrite: {resolved}")
    return resolved


def prepare_resume_path(path: Path) -> Path:
    """Validate an existing external chat file before reading it."""
    resolved = _external_path(path, must_exist=True)
    _require_owner_only_file(resolved)
    return resolved


def load_chat_session(path: Path) -> ChatSession:
    """Load a compatible owner-only transcript without accepting extra metadata."""
    resolved = prepare_resume_path(path)
    try:
        payload = json.loads(resolved.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as error:
        raise RunnerError("Chat file is not valid UTF-8 JSON.") from error
    return _validate_session_payload(payload)


def save_chat_session(path: Path, session: ChatSession, *, overwrite: bool) -> Path:
    """Persist only validated turns and selection IDs using mode 0600."""
    payload = _session_payload(session)
    _validate_session_payload(payload)
    serialized = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"

    if not overwrite:
        resolved = prepare_new_save_path(path)
        try:
            descriptor = os.open(
                resolved,
                os.O_WRONLY | os.O_CREAT | os.O_EXCL,
                0o600,
            )
        except FileExistsError as error:
            raise RunnerError(f"Chat file already exists; refusing to overwrite: {resolved}") from error
        with os.fdopen(descriptor, "w", encoding="utf-8") as chat_file:
            chat_file.write(serialized)
        os.chmod(resolved, 0o600)
        return resolved

    resolved = prepare_resume_path(path)
    descriptor, temporary_name = tempfile.mkstemp(
        prefix=f".{resolved.name}.",
        dir=resolved.parent,
        text=True,
    )
    temporary_path = Path(temporary_name)
    try:
        os.fchmod(descriptor, 0o600)
        with os.fdopen(descriptor, "w", encoding="utf-8") as chat_file:
            chat_file.write(serialized)
        os.replace(temporary_path, resolved)
        os.chmod(resolved, 0o600)
    except BaseException:
        temporary_path.unlink(missing_ok=True)
        raise
    return resolved


def run_live_session(
    *,
    client: Any,
    instructions: str,
    entries: Sequence[MemoryEntry],
    session: ChatSession,
    interactive: bool,
    explicit_message: str | None,
    input_func: Callable[[str], str],
    save_path: Path | None,
    resume_path: Path | None,
) -> None:
    """Wait for actual user text, then run one or more stateless requests."""
    if explicit_message is not None:
        if not explicit_message.strip():
            raise RunnerError("--message cannot be empty.")
        user_text = None if explicit_message.strip().casefold() in {"/quit", "/exit"} else explicit_message
    else:
        user_text = read_user_message(input_func)

    persist_path = resume_path or save_path
    overwrite = resume_path is not None

    while user_text is not None:
        request_turns = [*session.turns, {"role": "user", "content": user_text}]
        answer = create_response(client, instructions, entries, request_turns)
        session.turns.extend(
            [
                {"role": "user", "content": user_text},
                {"role": "assistant", "content": answer},
            ]
        )
        reply = f"Suns> {answer}"
        if terminal_colors_enabled():
            reply = f"{AGENT_COLOR}{reply}{RESET_COLOR}"
        print(reply)

        if persist_path is not None:
            persist_path = save_chat_session(persist_path, session, overwrite=overwrite)
            overwrite = True

        if not interactive:
            return
        user_text = read_user_message(input_func)


def print_dry_run(
    entries: Sequence[MemoryEntry],
    session: ChatSession,
    *,
    resumed: bool,
    message_provided: bool,
) -> None:
    """Describe metadata without showing prompt, memory content, chat text, or a key."""
    print("Dry run only: no API call was made.")
    print(f"Model: {MODEL}")
    print("Prompt file: validated; contents hidden.")
    print(f"Session: {'resume validated' if resumed else 'fresh'}")
    print(f"Prior chat turns: {len(session.turns)}")
    print(f"One-shot message: {'provided; contents hidden' if message_provided else 'not provided'}")
    if not entries:
        print("Selected memory entries: none")
        return

    print("Selected memory entries:")
    for entry in entries:
        print(f"- {entry.display_heading}")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Local, selection-only Responses API prototype for API Suns."
    )
    parser.add_argument(
        "--prompt-file",
        required=True,
        type=Path,
        help="UTF-8 instructions file outside this repository checkout.",
    )
    parser.add_argument(
        "--entry",
        action="append",
        default=[],
        metavar="ID_OR_EXACT_HEADING",
        help="Explicit shared-continuity entry selection; repeat for multiple entries.",
    )

    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="Validate without an API call.")
    mode.add_argument("--live", action="store_true", help="Make Responses API calls.")
    parser.add_argument(
        "--interactive",
        action="store_true",
        help="Continue a local-history loop; requires --live.",
    )
    parser.add_argument(
        "--message",
        help="Explicit one-shot user text; incompatible with --interactive.",
    )

    persistence = parser.add_mutually_exclusive_group()
    persistence.add_argument(
        "--save-chat",
        type=Path,
        help="Create a new owner-only JSON transcript outside the repository.",
    )
    persistence.add_argument(
        "--resume-chat",
        type=Path,
        help="Resume and explicitly update a compatible owner-only JSON transcript.",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    try:
        if args.interactive and not args.live:
            raise RunnerError("--interactive requires --live.")
        if args.interactive and args.message is not None:
            raise RunnerError("--message is for one-shot mode and cannot be used with --interactive.")
        if args.resume_chat is not None and args.entry:
            raise RunnerError("A resumed chat reuses its saved selection; do not add --entry.")

        instructions = load_prompt_file(args.prompt_file)
        save_path = prepare_new_save_path(args.save_chat) if args.save_chat else None
        resume_path = prepare_resume_path(args.resume_chat) if args.resume_chat else None

        if resume_path is not None:
            session = load_chat_session(resume_path)
            entries = select_memory_entries(MEMORY_FILE, session.selected_entry_ids)
        else:
            entries = select_memory_entries(MEMORY_FILE, args.entry)
            session = new_chat_session(entries)

        if not args.live:
            print_dry_run(
                entries,
                session,
                resumed=resume_path is not None,
                message_provided=args.message is not None,
            )
            return 0

        client = create_live_client()
        run_live_session(
            client=client,
            instructions=instructions,
            entries=entries,
            session=session,
            interactive=args.interactive,
            explicit_message=args.message,
            input_func=input,
            save_path=save_path,
            resume_path=resume_path,
        )
        return 0
    except RunnerError as error:
        print(f"error: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
