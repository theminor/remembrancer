"""Pipeline prompts.

The repo ships generic wording. The exact wording tuned by a production
practice (name examples, case-management system names, house phrasing) is
user data: point config `authoring.prompts_dir` at a directory containing
any of these override files and they replace the defaults VERBATIM:

    clean_rules.txt      (receives {today} and {attorney} substitution)
    keys_spec.txt        (extraction JSON spec)
    scope_recap.txt      scope block when [ATTORNEY RECAP] is present
    scope_default.txt    scope block when no recap
    assignments_head.txt header above the verified-assignment list
    assignments_none.txt replacement list header when zero assignments
    style_intro.txt      preface before the gold example memo
    draft_note.txt       appended to the draft system prompt
    critique_rules.txt   audit instructions (before DRAFT:)
    revise_rules.txt     revision instructions (before DRAFT:)

The structural scaffolding (recap tags, where the transcript and draft are
appended) is NOT overridable; only the instruction prose is.
"""
from __future__ import annotations

import re
from pathlib import Path

RECAP_OPEN = "[ATTORNEY RECAP]"
RECAP_CLOSE = "[/ATTORNEY RECAP]"

SYS_CLEAN = "You are a meticulous legal transcription editor."
SYS_ANALYST = "You are a legal meeting analyst. Output JSON only."


class PromptSet:
    """Built-in prompts with optional verbatim overrides from a directory."""

    FILES = {
        "clean_rules": "clean_rules.txt",
        "keys_spec": "keys_spec.txt",
        "scope_recap": "scope_recap.txt",
        "scope_default": "scope_default.txt",
        "assignments_head": "assignments_head.txt",
        "assignments_none": "assignments_none.txt",
        "style_intro": "style_intro.txt",
        "draft_note": "draft_note.txt",
        "critique_rules": "critique_rules.txt",
        "revise_rules": "revise_rules.txt",
    }

    def __init__(self, prompts_dir: str | None = None):
        self.dir = Path(prompts_dir).expanduser() if prompts_dir else None

    def _static(self, name: str, default: str) -> str:
        if self.dir:
            f = self.dir / self.FILES[name]
            if f.is_file():
                return f.read_text(encoding="utf-8").rstrip("\n")
        return default

    # ---- pass 1 -------------------------------------------------------------

    def clean_prompt(self, transcript: str, today: str, attorney_name: str = "") -> str:
        rules = self._static("clean_rules", _CLEAN_RULES)
        rules = rules.replace("{today}", today)
        rules = rules.replace(
            "{attorney}", attorney_name.strip() if attorney_name.strip() else "ATTORNEY NAME"
        )
        return rules + "\n\nRAW TRANSCRIPT:\n\n" + transcript

    # ---- pass 2 -------------------------------------------------------------

    @property
    def keys_spec(self) -> str:
        return self._static("keys_spec", _KEYS_SPEC)

    # ---- scope / assignments --------------------------------------------------

    def scope_block(self, cleaned: str) -> str:
        if RECAP_OPEN in (cleaned or ""):
            return self._static("scope_recap", _SCOPE_RECAP)
        return self._static("scope_default", _SCOPE_DEFAULT)

    def assignments_block(self, kept: list) -> str:
        if kept:
            head = self._static("assignments_head", _ASSIGN_HEAD)
            lines = []
            for a in kept:
                who = str(a.get("assignee", "unspecified")).strip()
                # generic placeholder reads oddly in the memo body:
                # "Attorney to draft..." -> "Firm to draft..."
                if re.fullmatch(r"(?i)(the )?attorney|(the )?lawyer", who):
                    who = "Firm"
                lines.append(f"- {who}: {a.get('task', '')}")
            return head + "\n\n" + "\n".join(lines) + "\n"
        return self._static("assignments_none", _ASSIGN_NONE)

    # ---- pass 3 -------------------------------------------------------------

    def style_intro(self) -> str:
        return self._static("style_intro", _STYLE_INTRO)

    def style_block(self, example_memo: str) -> str:
        if not (example_memo or "").strip():
            return ""
        return "\n\n## STYLE EXAMPLE\n" + self.style_intro() + "\n\n" + example_memo.strip()

    def draft_note(self) -> str:
        return self._static("draft_note", _DRAFT_NOTE)

    def critique_tail(self, memo: str) -> str:
        return self._static("critique_rules", _CRITIQUE_RULES) + f"\n\nDRAFT:\n\n{memo}"

    def revise_tail(self, memo: str, critique: str) -> str:
        return (
            self._static("revise_rules", _REVISE_RULES)
            + f"\n\nDRAFT:\n\n{memo}\n\nAUDIT FINDINGS:\n\n{critique}"
        )


# ---------------------------------------------------------------------------
# Built-in generic wording. Semantics mirror a production-hardened pipeline;
# only firm-specific proper nouns are genericized.
# ---------------------------------------------------------------------------

_CLEAN_RULES = (
    "Today's date is {today}. Clean this raw meeting transcript "
    "(likely from an automatic recorder):\n"
    "1. Remove filler words, false starts, and repeated words.\n"
    "2. Resolve speaker labels: recorders often split one person across "
    "multiple labels (Speaker 1 and Speaker 4 may be the same person). "
    "Merge them. Label each speaker by ROLE: ATTORNEY, CLIENT, SPOUSE, "
    "ADVISOR, UNKNOWN. Use names stated aloud. The attorney is always "
    "{attorney}.\n"
    "3. Fix obvious transcription errors in legal terminology where "
    "context is clear; keep the original in brackets when unsure.\n"
    "4. Where a person's name is stated along with a relationship "
    "(brother, sister, adult child), keep the relationship.\n"
    "5. Do NOT summarize, reorder, or omit substance. Return the "
    "cleaned transcript only, one blank line between speaker turns.\n"
    "6. End-of-meeting recap: if the attorney closes by recapping the "
    "meeting's important points (signals: 'let me recap', 'to summarize', "
    "'so let me make sure I captured everything', 'here is where we are'), "
    "wrap that recap between two lines containing exactly "
    "[ATTORNEY RECAP] and [/ATTORNEY RECAP]. Copy the recap's words "
    "verbatim inside the tags. If no such recap exists, add no tags."
)

_KEYS_SPEC = (
    "Extract a JSON object with exactly these keys (null / [] where not "
    "discussed; never guess):\n"
    "- meeting_date, purpose\n"
    "- attendees: [{name, role}]   # use the FULL name when stated\n"
    "- background_context: [str]\n"
    "- decisions_made: [str]\n"
    "- client_preferences: [str]\n"
    "- objections_or_open_questions: [str]\n"
    "- questions_answered: [str]\n"
    "- drafting_data: {primary_vehicle, marital_gift_structure, "
    "specific_bequests, residue_distribution, protective_trusts, "
    "executor, trustee, poa_agent, healthcare_agent, guardians}\n"
    "- business_entities: [{name, description, handling}]\n"
    "- real_property: [{address, description, handling}]\n"
    "- financial_and_funding: [str]\n"
    "- contact_info_mentioned: {names, addresses, phones, emails}\n"
    "- fees_discussed\n"
    "- explicit_assignments: [{assignee, task, verbatim_quote}]\n"
    "ASSIGNMENT RULE (strict; enforced programmatically): create an "
    "explicit_assignments entry ONLY when, in the meeting, a person was "
    "DIRECTLY told, asked, or instructed to do something (for example, one "
    "participant saying to another by name: 'pull the vesting deeds' or "
    "'get us the corporate books'). Narration and advice are NOT "
    "assignments: statements like 'the clients were advised they must fund "
    "the bank accounts' or 'drafts will be mailed for review', and "
    "anything about what someone will need or want to do later, must "
    "never become an assignment. Never infer assignments from practice, "
    "custom, or common sense. If nobody was directly instructed to do "
    "anything, explicit_assignments is []. verbatim_quote must be copied "
    "WORD FOR WORD from the transcript (8 to 25 words spanning the "
    "instruction); paraphrased quotes are rejected automatically.\n"
    "FORMAT RULES: convert spoken money amounts to numerals ('$32,000', "
    "'$1 million'); capture every account or plan type mentioned (529, "
    "IRA, 401(k), HSA, pension, trust, LLC, partnership) and its owner; "
    "capture financial institutions, employers, prior drafters, and "
    "advisors named even once; include attendees covering firm staff "
    "present with their stated names; include stated addresses with ZIP "
    "codes. attendees: EVERY person who actually participated - heard "
    "speaking or directly addressed ('Sam, pull the deeds'). A person "
    "merely talked ABOUT in the third person ('Sam will handle that', "
    "'his sister lives out of state') is NOT an attendee: record them "
    "in background_context or the relevant field instead. If a name is "
    "spoken while addressing someone, name that attendee; use a role "
    "placeholder only when the transcript gives no name. where a "
    "succession order was discussed, record it as a "
    "chain string ('Grantors; then X; then Y'). Annotate person names with "
    "stated relationships in parentheses. If descendants'/protective trust "
    "co-trustee and sole-trustee ages are identical, record 'Self-Trustee "
    "at age N'.\n"
    "Honor in-meeting corrections and reversals: report only the FINAL "
    "position, and note the change if it matters.\n"
    "EXCLUDE from every field: greetings and personal conversation (family, "
    "health, vacations, hobbies) that bears no direct relevance to the "
    "legal work.\n"
    "Return ONLY valid JSON."
)

_SCOPE_RECAP = (
    "SCOPE (RECAP-AUTHORED): the transcript contains the attorney's "
    "closing recap between [ATTORNEY RECAP] tags. That recap defines "
    "what this memorandum covers: every memo topic must trace back to "
    "a recap point. The recap controls spelling, names, numbers, and "
    "the final position on any decision it mentions. Transcript detail "
    "fills in facts UNDER recap topics only. Discussion unrelated to "
    "any recap point is omitted, including all small talk.\n"
)

_SCOPE_DEFAULT = (
    "SCOPE: cover substantive legal content only. Exclude greetings and "
    "personal conversation (family, health, vacations, hobbies, commutes) "
    "that bears no direct relevance to the legal work.\n"
)

_ASSIGN_HEAD = (
    "VERIFIED ASSIGNMENTS (complete list; every entry was quote-checked "
    "against the transcript by the pipeline): The memorandum's checklist, "
    "directives, and open-items content must come from exactly these "
    "items, grouped by assignee. Rephrase into memorandum voice but "
    "change neither the assignee nor the substance, and add NOTHING "
    "else to any list. If the meeting implied further steps, leave them "
    "out; only items somebody was directly told to do belong here."
)

_ASSIGN_NONE = (
    "VERIFIED ASSIGNMENTS: none. Nobody was directly told to do anything "
    "during this meeting. The memorandum must contain NO to-do lists, staff "
    "directives, next-step sections, or open-item checklists of any kind.\n"
)

_STYLE_INTRO = (
    "Below is an EXAMPLE memorandum written by this firm for a "
    "DIFFERENT client. Copy its structure, section order, heading "
    "labels, chain notation ('A; then B'), relationship "
    "parentheticals, section-omission behavior, and prose voice. It "
    "is for STYLE ONLY: NEVER reuse any name, address, entity, date, "
    "or fact from it; every fact in your output must come from this "
    "meeting's facts and transcript. NOTE: the example's checklist "
    "entries are formatting samples only; for THIS memorandum the "
    "checklist content comes solely from the VERIFIED ASSIGNMENTS "
    "block below."
)

_DRAFT_NOTE = (
    "\n\nNOTE FOR THIS PASS: ignore any instruction to generate a "
    "document or send an email - no tools are available here. "
    "Produce the complete memorandum text only. The memorandum must "
    "account for every item in the extracted FACTS and Key Drafting "
    "Data above: every dollar amount, account or plan type, "
    "institution, entity, property, and named attendee (including firm "
    "staff present) must appear somewhere in the memo unless it plainly "
    "contradicts a later in-meeting correction. If the extracted facts "
    "contain ANY names, addresses, phone numbers, or emails under "
    "contact_info_mentioned, the memorandum MUST end with a 'Contact "
    "Information' section reproducing every one of them exactly as "
    "extracted. NEVER state legal rules, statutory thresholds, limits, "
    "or deadlines from outside knowledge: every number and legal "
    "statement must come from the transcript itself. Checklist, "
    "directive, and open-item content comes exclusively from the "
    "VERIFIED ASSIGNMENTS block in the user message; do not create, "
    "extend, or helpfully complete any list.\n"
)

_CRITIQUE_RULES = (
    "\n\nVERIFICATION TASK: The draft below was produced from the facts "
    "and transcript above. Audit it and report as a short list: "
    "(a) COVERAGE - compare the draft line by line against the extracted "
    "FACTS and Key Drafting Data above and list EVERY omitted amount, "
    "account or plan type, institution, entity, property, named attendee, "
    "or discussed legal point (this list must be exhaustive; omissions "
    "here are the most serious findings); (b) draft statements "
    "unsupported by the transcript - including any name, address, or "
    "fact taken from the STYLE EXAMPLE rather than this meeting, and "
    "including ANY legal rule, statutory threshold, limit, or deadline "
    "supplied from general legal knowledge rather than spoken in the "
    "meeting (these must be deleted even when legally accurate); "
    "(c) speaker misattributions; (d) proper nouns (names, addresses, "
    "entities) spelled differently from the transcript - pick the "
    "spelling the transcript supports; (e) any to-do, directive, "
    "assignment, or next step in the draft that is NOT on the VERIFIED "
    "ASSIGNMENTS list above (quote each one's exact wording so it can "
    "be deleted). Scope limit for (e): only FORWARD-LOOKING commitments "
    "- to-dos, scheduled actions, or next steps promised for after the "
    "meeting. Past-tense descriptions of what someone said, asked, or "
    "requested DURING the meeting are ordinary transcript facts judged "
    "only under (b): when the transcript supports them they must be "
    "KEPT, never flagged for deletion. (f) draft content unrelated "
    "to the [ATTORNEY RECAP] scope or to the legal work (delete). "
    "Ignore formatting, contact info already filed in the firm's case "
    "management system, and style. "
    "Restoring items listed under (a) is REQUIRED; adding anything not "
    "supported by the transcript is FORBIDDEN; both directions matter "
    "equally. If there are no such issues, respond with exactly: "
    "No issues."
)

_REVISE_RULES = (
    "\n\nREVISED DRAFT TASK: The draft below was produced from the facts "
    "and transcript above and audited. Fix ALL of the audited issues, "
    "including restoring every omission listed under COVERAGE (amounts, "
    "plan types, institutions, entities, properties, named attendees, "
    "legal points), "
    "then output the complete corrected memorandum per the required "
    "structure. For any finding that a statement or list item is "
    "unsupported or fabricated, DELETE that language entirely rather "
    "than softening it or rephrasing it into an implied obligation. "
    "Never delete a past-tense account of what a participant said or "
    "requested during the meeting merely because it resembles a to-do: "
    "if the transcript supports it, it is a fact and stays. "
    "The memorandum's checklists must contain exactly the VERIFIED "
    "ASSIGNMENTS list, nothing added and nothing reassigned."
)
