# API Suns Prototype

Minimal local Python runner for a user-supplied instruction file, actual terminal chat turns, and explicitly selected entries from `../memory/personal/shared-continuity.md`.

## Request and memory boundaries

- Model is fixed to `gpt-5.6-sol`
- The local prompt file is sent through the Responses API `instructions` field. It is never stored in a local chat file.
- Selected continuity is sent separately as a marked developer-context item.
- Actual user and assistant turns are sent as separate role-bearing input messages.
- No `conversation` or `previous_response_id` is used. Multi-turn state is replayed locally.
- Memory defaults to none. Each included entry requires a repeated `--entry` selector by ID or exact heading.
- The memory path is fixed; the runner has no automatic retrieval and no option to load AU or other repository files.
- Prompt and chat files inside this repository are rejected. Keep them outside the checkout.
- Live mode must be explicit with `--live` and reads `OPENAI_API_KEY` from the caller environment through the OpenAI SDK.
- Dry run is the default and shows only selection/session metadata, never prompt, chat, memory content, or a key.
- The runner uploads no files and uses no hosted tools or vector database.

## Terminal input

Both one-shot and interactive live modes wait for actual user text before the first request.

On a color terminal, Set `NO_COLOR=1` for plain text. 

- Normal input: type one line and press Enter to send it. Type `\n` to insert a line break on send, or `\\n` to send a literal `\n`. The multiline draft does not expand these shortcuts.
- `/multiline`: start a draft. Enter adds each line, including blank lines.
- `/send`: submit the complete multiline draft as one user message.
- `/cancel`: discard the draft and return to `You>`.
- `/quit` or `/exit`: end without sending another message.
- EOF or interrupt during a multiline draft discards the entire partial draft.

For one-shot mode, `--message 'text'` supplies the user turn explicitly. It cannot be combined with `--interactive`. Avoid `--message` when shell history should not contain the text.

## Local save and resume

Saving is opt-in. A normal run is always a clean, fresh session with no prior turns and no selected memory unless `--entry` is supplied.

- `--save-chat PATH` creates a new JSON chat with mode `0600`. It refuses an existing path rather than overwriting it.
- `--resume-chat PATH` validates and explicitly updates that same owner-only chat after each completed exchange. Do not combine it with `--entry`; the saved selection IDs are reused.
- Invalid JSON, unknown fields, wrong schema/model/memory source, invalid roles, incomplete turns, missing entry IDs, wrong ownership, or group/world permissions fail closed before an API request.

A saved transcript may itself discuss private notes because it contains the visible chat. It persists exactly:

- schema version, fixed model, and fixed memory-source identifier;
- selected continuity entry IDs;
- completed visible user and assistant text turns.

It never persists the API key, instruction/prompt text, raw continuity sections, response IDs, reasoning items, or server conversation state.

On resume, the runner replays the stored visible user/assistant turns, resolves the saved entry IDs against the current shared-continuity file and sends those selected sections as marked context, uses the current prompt file as `instructions`, then adds the new user message.

## Setup

Run these commands in the existing terminal:

```zsh
cd /Users/CST/Desktop/smth/forSRS/api-suns-prototype
python3 -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
python -m unittest -v test_runner.py
```

Create the instruction file and optional chat directory outside the repository:

```zsh
mkdir -p /private/tmp/api-suns
mkdir -m 700 -p /private/tmp/api-suns/chats
${EDITOR:-nano} /private/tmp/api-suns/instructions.txt
```

## Dry runs

Fresh session with no memory:

```zsh
python runner.py --prompt-file /private/tmp/api-suns/instructions.txt --dry-run
```

Fresh session with selected entries:

```zsh
python runner.py --prompt-file /private/tmp/api-suns/instructions.txt --entry 3 --entry 9 --dry-run
```

Validate a saved session without replaying private chat content to the terminal:

```zsh
python runner.py --prompt-file /private/tmp/api-suns/instructions.txt --resume-chat /private/tmp/api-suns/chats/first.chat.json --dry-run
```

An exact heading shown by dry run is also accepted as a selector. Missing, empty, or ambiguous selectors fail closed.

## User-run live modes

If the key is not already exported, enter it without echoing it:

```zsh
read -s "OPENAI_API_KEY?OPENAI_API_KEY: "
export OPENAI_API_KEY
echo
```

One-shot mode that waits at `You>`:

```zsh
python runner.py --prompt-file /private/tmp/api-suns/instructions.txt --entry 3 --live
```

One-shot mode with explicit text:

```zsh
python runner.py --prompt-file /private/tmp/api-suns/instructions.txt --entry 3 --message 'Hello, Suns.' --live
```

Fresh interactive session with no memory:

```zsh
python runner.py --prompt-file /private/tmp/api-suns/instructions.txt --live --interactive
```

New saved interactive session:

```zsh
python runner.py --prompt-file /private/tmp/api-suns/instructions.txt --entry 3 --save-chat /private/tmp/api-suns/chats/first.chat.json --live --interactive
```

Resume and explicitly update that session:

```zsh
python runner.py --prompt-file /private/tmp/api-suns/instructions.txt --resume-chat /private/tmp/api-suns/chats/first.chat.json --live --interactive
```

Start clean after a resumed session by omitting both `--resume-chat` and `--entry`:

```zsh
python runner.py --prompt-file /private/tmp/api-suns/instructions.txt --live --interactive
```

Optionally remove the key from the shell afterward:

```zsh
unset OPENAI_API_KEY
```
# a-harness-experiment-stuff
