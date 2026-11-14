# Remembrancer

*The court office whose job was recording proceedings so they'd be
remembered. Yours does it for meetings.*

Turn meeting recordings and transcripts into legal meeting memos that
**refuse to hallucinate action items**. A four-pass LLM pipeline with
deterministic guardrails in Python, built for self-hosted AI: point it
at any OpenAI-compatible server and (optionally) a local Whisper ASR,
and no audio or transcript ever leaves your network.

## What makes it different from AI notetakers

Most meeting-AI tools summarize freely, which means they confidently
invent "next steps" from narration and advice. Remembrancer treats
fabrication as the primary failure mode:

- **Quote-anchored extraction.** Every action item must carry a
  word-for-word quote of a direct instruction from the transcript;
  Python verifies each quote and *deletes* unsupported items before
  drafting. Narration never becomes a to-do.
- **Recap-authoritative scope.** A closing recap by the note-taker (when
  recorded) controls what the memo covers; small talk is excluded by
  rule, not hope.
- **Bidirectional audit.** The draft is audited in both directions:
  fabrications (invented to-dos, style-example bleed, outside legal
  knowledge) are deleted outright, while omissions - amounts, plan
  types, institutions, named attendees left out of the draft - must be
  restored. The fabrication check targets only forward-looking
  commitments, so past-tense meeting facts are never collaterally
  deleted.
- **Deterministic delivery.** Document generation and email are pure
  Python - the language model never touches the delivery path.

## Pipeline

```
audio (optional) -> local ASR + diarization -> transcript
transcript -> pass 1: clean, merge speaker labels, role tags, recap tags
           -> pass 2: structured fact extraction + verbatim-quote
                      verification (Python deletes unsupported items)
           -> pass 3: draft -> critique -> revise
           -> pass 4: DOCX on your letterhead + email + local note
```

Every stage checkpoints; re-run any stage without re-spending the
earlier ones (`--from-stage`). LLM and ASR endpoints are config-selected
with per-stage overrides, so swapping models or inference engines is a
config edit.

## Status

Pipeline is production-hardened: all four passes, deterministic
`Present:` header, letterhead DOCX + email delivery, and a
golden-recording parity harness (5 real-meeting fixtures) converging at
zero fabricated content, with a 43k-character transcript turning into a
complete memo in ~90 seconds on a single V100 next to an active LLM
server. The ASR service (`asr/`) ships here too: batch transcription +
pyannote diarization behind an OpenAI-style endpoint. Web UI / phone
capture and a searchable meeting library follow in later phases.

## Quickstart (dev)

```bash
python3 -m venv .venv && . .venv/bin/activate
pip install -e .
mkdir -p ~/.remembrancer
cp config/remembrancer.example.yaml ~/.remembrancer/config.yaml   # edit endpoints/model
printf 'REM_LLM_API_KEY="your-key"\n' > ~/.remembrancer/env && chmod 600 ~/.remembrancer/env
rem llm-test                     # the tool sources ~/.remembrancer/env itself
rem run meeting-transcript.txt   # .txt in; or point asr.base_url (asr/README.md)
                                 # and pass the audio file directly
```

## Personal data policy

This repo is public and stays scrubbed: no email addresses, hostnames,
IP addresses, letterhead, client names, or recordings - not in files,
not in git history. All personalization lives in `~/.remembrancer/`,
outside this directory tree entirely. Test fixtures containing real
meeting data are never placed inside the repository: the parity harness
reads fixtures by absolute path from `~/.remembrancer/` and skips when
absent; only synthetic fixtures ship here. `scripts/check_pii.sh` gates
the tree; run it before every push.

## License

MIT - see [LICENSE](LICENSE).
