"""Turn a broadcast script and FAQ into Dograh prompts and a Dograh workflow definition.

The script is split into sections (one Dograh node each) and numbered segments of 2-4 sentences, so the avatar can
stop for a question and replay the interrupted segment. Pure functions only: no database or network access.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

WORDS_PER_SECOND = 2.5          # about 150 words a minute
SEGMENT_TARGET_WORDS = 70       # auto-split packs sentences up to about this many words
SEGMENT_MAX_WORDS = 90
SEGMENT_MIN_WORDS = 8
ANSWER_MAX_WORDS = 50
FAQ_PROMPT_MAX_CHARS = 20_000   # larger FAQs should be uploaded to Dograh as a document
SECTION_MAX_SEGMENTS = 25

DEFAULT_GREETING = "Namaste {{initial_context.name | fallback:ji}}! I'm the AI avatar of {persona}."
DEFAULT_CLOSING = "Thank you for your time. If you'd like to talk to our team, leave your number and they'll call you."

_HEADING_RE = re.compile(r"^\s*#{1,6}\s*(.*?)\s*$")
_SECTION_PREFIX_RE = re.compile(r"^(?:section|part|भाग)\s*\d+\s*[:.\-–—]\s*", re.I)
_SUMMARY_RE = re.compile(r"^\s*summary\s*:\s*(.*)$", re.I)
_MARKER_RE = re.compile(r"^\s*\[\s*\d+(?:\.\d+)?\s*\]\s*(.*)$")
_SENTENCE_END_RE = re.compile(r"(?<=[.!?।])[\"'”’)]*\s+")
_ABBREVIATIONS = {"mr.", "mrs.", "ms.", "dr.", "st.", "vs.", "etc.", "e.g.", "i.e.", "no.", "approx.", "pvt.", "ltd."}
_WEAK_STARTS = ("and ", "also ", "but ", "so ", "or ", "then ", "aur ", "lekin ", "तथा ", "और ", "लेकिन ")
_TEMPLATE_RE = re.compile(r"\{\{\s*([^|\s}]+)")
_URL_RE = re.compile(r"https?://|www\.", re.I)


@dataclass
class Issue:
    level: str        # "error" blocks generation, "warning" is advice
    where: str        # "1.2", "Section 3", "FAQ", "Greeting"
    message: str

    def as_dict(self) -> dict:
        return {"level": self.level, "where": self.where, "message": self.message}


@dataclass
class Segment:
    number: str
    text: str

    @property
    def words(self) -> int:
        return len(self.text.split())

    @property
    def seconds(self) -> float:
        return round(self.words / WORDS_PER_SECOND, 1)


@dataclass
class Section:
    index: int
    title: str
    summary: str = ""
    segments: list[Segment] = field(default_factory=list)

    @property
    def seconds(self) -> float:
        return round(sum(s.seconds for s in self.segments), 1)


@dataclass
class FaqEntry:
    question: str
    answer: str
    covered_in: str = ""


@dataclass
class Faq:
    facts: list[str] = field(default_factory=list)
    questions: list[FaqEntry] = field(default_factory=list)
    forbidden: list[tuple[str, str]] = field(default_factory=list)   # (topic, line to say)
    raw: str = ""


@dataclass
class ScriptConfig:
    persona_name: str = ""
    greeting: str = ""
    closing: str = ""
    languages: str = "both"          # en | hi | both
    script_text: str = ""
    faq_text: str = ""
    kb_mode: str = "prompt"          # prompt | documents
    document_uuids: list[str] = field(default_factory=list)


# ---------------------------------------------------------------- parsing


def split_sentences(text: str) -> list[str]:
    parts = [p for p in _SENTENCE_END_RE.split(text.strip()) if p.strip()]
    # Re-join pieces that were split after an abbreviation such as "Dr."
    out: list[str] = []
    for part in parts:
        if out and out[-1].split()[-1].lower() in _ABBREVIATIONS:
            out[-1] = f"{out[-1]} {part}"
        else:
            out.append(part.strip())
    return out


def _pack(sentences: list[str]) -> list[str]:
    segments: list[str] = []
    current: list[str] = []
    count = 0
    for sentence in sentences:
        n = len(sentence.split())
        if current and count + n > SEGMENT_TARGET_WORDS:
            segments.append(" ".join(current))
            current, count = [], 0
        current.append(sentence)
        count += n
    if current:
        segments.append(" ".join(current))
    return segments


def _auto_segments(block: str) -> list[str]:
    """Split free text into segments: paragraphs always break, long paragraphs are packed by sentence."""
    out: list[str] = []
    for para in re.split(r"\n\s*\n", block):
        para = " ".join(para.split())
        if para:
            out.extend(_pack(split_sentences(para)))
    return out


def parse_script(text: str) -> list[Section]:
    sections: list[Section] = []
    current: Section | None = None
    explicit: list[str] | None = None     # text of explicitly marked segments in the current section
    loose: list[str] = []                 # lines not yet inside a marked segment

    def flush_loose():
        nonlocal loose
        if current is not None and "".join(loose).strip():
            for chunk in _auto_segments("\n".join(loose)):
                _add(chunk)
        loose = []

    def _add(text_: str):
        assert current is not None
        current.segments.append(Segment(number="", text=" ".join(text_.split())))

    def close_section():
        nonlocal explicit
        flush_loose()
        explicit = None

    for raw_line in (text or "").replace("\r\n", "\n").split("\n"):
        heading = _HEADING_RE.match(raw_line)
        if heading:
            close_section()
            title = _SECTION_PREFIX_RE.sub("", heading.group(1)).strip() or f"Section {len(sections) + 1}"
            current = Section(index=len(sections) + 1, title=title)
            sections.append(current)
            continue
        if current is None:
            if not raw_line.strip():
                continue
            current = Section(index=1, title="Script")
            sections.append(current)
        summary = _SUMMARY_RE.match(raw_line)
        if summary and not current.segments and not "".join(loose).strip():
            current.summary = summary.group(1).strip()
            continue
        marker = _MARKER_RE.match(raw_line)
        if marker:
            flush_loose()
            explicit = [marker.group(1)]
            _add(marker.group(1))
            continue
        if explicit is not None:
            # Continuation lines belong to the marked segment until a blank line
            if raw_line.strip():
                current.segments[-1].text = f"{current.segments[-1].text} {raw_line.strip()}".strip()
            else:
                explicit = None
            continue
        loose.append(raw_line)
    close_section()

    sections = [s for s in sections if s.segments or s.summary]
    for i, section in enumerate(sections, start=1):
        section.index = i
        section.segments = [seg for seg in section.segments if seg.text]
        for j, seg in enumerate(section.segments, start=1):
            seg.number = f"{i}.{j}"
    return sections


def parse_faq(text: str) -> Faq:
    faq = Faq(raw=(text or "").strip())
    block = "QUESTIONS"
    entry: FaqEntry | None = None
    topic: str | None = None
    for line in faq.raw.split("\n"):
        stripped = line.strip()
        heading = _HEADING_RE.match(line)
        if heading:
            name = heading.group(1).upper()
            block = "FACTS" if "FACT" in name else "FORBIDDEN" if ("NOT" in name or "FORBID" in name) else "QUESTIONS"
            entry, topic = None, None
            continue
        if not stripped:
            continue
        low = stripped.lower()
        if block == "FACTS":
            faq.facts.append(stripped)
        elif block == "FORBIDDEN":
            if low.startswith("topic:"):
                topic = stripped[6:].strip()
                faq.forbidden.append((topic, ""))
            elif low.startswith("say:") and faq.forbidden:
                faq.forbidden[-1] = (faq.forbidden[-1][0], stripped[4:].strip())
        else:
            if low.startswith("q:"):
                entry = FaqEntry(question=stripped[2:].strip(), answer="")
                faq.questions.append(entry)
            elif low.startswith("a:") and entry is not None:
                entry.answer = stripped[2:].strip()
            elif low.startswith("covered in:") and entry is not None:
                entry.covered_in = stripped[11:].strip()
            elif entry is not None and entry.answer:
                entry.answer = f"{entry.answer} {stripped}"
    return faq


# ---------------------------------------------------------------- checks


def check(cfg: ScriptConfig, sections: list[Section], faq: Faq) -> list[Issue]:
    issues: list[Issue] = []
    add = lambda level, where, msg: issues.append(Issue(level, where, msg))  # noqa: E731

    if not cfg.persona_name.strip():
        add("error", "Settings", "Enter the name of the person the avatar represents.")
    if not sections:
        add("error", "Script", "Paste the script first.")
    greeting = greeting_text(cfg)
    if "ai" not in re.findall(r"[a-z]+", greeting.lower()) and "एआई" not in greeting:
        add("warning", "Greeting", "Say in the greeting that this is an AI avatar, so viewers aren't misled.")
    if len(sections) == 1 and len(sections[0].segments) > 8:
        add("warning", "Script", "Add # headings to split the script into sections. Each section becomes one Dograh "
                                 "node, which keeps prompts short and resumes accurate.")

    for section in sections:
        where = f"Section {section.index}"
        if not section.summary:
            add("warning", where, "Add a 'Summary:' line. The avatar uses it to answer \"what's coming up?\"")
        if not section.segments:
            add("error", where, "This section has no text.")
        if len(section.segments) > SECTION_MAX_SEGMENTS:
            add("warning", where, f"{len(section.segments)} segments is long for one node. Split it into two sections.")
        for seg in section.segments:
            if seg.words > SEGMENT_MAX_WORDS:
                add("warning", seg.number, f"{seg.words} words (about {round(seg.seconds)} s). Keep segments under "
                                           f"{SEGMENT_MAX_WORDS} words so a resume repeats only a few seconds.")
            elif seg.words < SEGMENT_MIN_WORDS and len(section.segments) > 1:
                add("warning", seg.number, "Very short. Merge it with the next segment if it doesn't stand alone.")
            if seg.text.lower().startswith(_WEAK_STARTS):
                add("warning", seg.number, "Starts with a joining word. It's replayed on its own after a question, "
                                           "so it should make sense without the segment before it.")
            if re.search(r"\d", seg.text):
                add("warning", seg.number, "Contains digits. Write numbers the way they should be spoken "
                                           "(\"twenty-four seven\", \"nine hundred ninety-nine rupees\").")
            if _URL_RE.search(seg.text):
                add("warning", seg.number, "Contains a web address. Say it the way a person would, or leave it out.")

    for text, where in ((cfg.script_text, "Script"), (cfg.faq_text, "FAQ"), (cfg.greeting, "Greeting"),
                        (cfg.closing, "Closing")):
        for var in _TEMPLATE_RE.findall(text or ""):
            if not var.startswith("initial_context."):
                add("error", where, f"'{{{{{var}}}}}' is not a value this app sends. Use "
                                    "{{initial_context.name}}, {{initial_context.viewer_id}} or "
                                    "{{initial_context.source}}, or remove the braces.")

    section_numbers = {str(s.index) for s in sections}
    if not faq.raw:
        add("warning", "FAQ", "No FAQ yet. Without one the avatar can only say it doesn't know.")
    for entry in faq.questions:
        where = f"FAQ: {entry.question[:40]}"
        if not entry.answer:
            add("error", where, "This question has no 'A:' answer.")
        elif len(entry.answer.split()) > ANSWER_MAX_WORDS:
            add("warning", where, f"Answer is {len(entry.answer.split())} words. Keep spoken answers under "
                                  f"{ANSWER_MAX_WORDS}.")
        if entry.covered_in:
            nums = re.findall(r"\d+", entry.covered_in)
            if nums and nums[0] not in section_numbers:
                add("warning", where, f"'Covered in: {entry.covered_in}' doesn't match a section of the script.")
    for topic, say in faq.forbidden:
        if not say:
            add("warning", f"FAQ: {topic[:40]}", "This DO NOT ANSWER topic has no 'Say:' line.")
    if cfg.kb_mode == "prompt" and len(faq.raw) > FAQ_PROMPT_MAX_CHARS:
        add("error", "FAQ", f"The FAQ is {len(faq.raw):,} characters, too long to put in the prompt. Upload it to "
                            "Dograh as a document and choose 'Dograh documents' instead.")
    if cfg.kb_mode == "documents" and not cfg.document_uuids:
        add("error", "Knowledge base", "Add the Dograh document IDs, or choose 'In the prompt'.")
    return issues


# ---------------------------------------------------------------- generation


def greeting_text(cfg: ScriptConfig) -> str:
    persona = cfg.persona_name.strip() or "[Your Name]"
    return (cfg.greeting.strip() or DEFAULT_GREETING).replace("{persona}", persona)


def _language_rule(languages: str) -> str:
    if languages == "en":
        return "- Speak English. If the viewer speaks Hindi, reply briefly in Hindi, then resume the script in English."
    if languages == "hi":
        return "- Speak Hindi. If the viewer speaks English, answer in English, then resume the script in Hindi."
    return ("- If the viewer speaks Hindi, answer in Hindi; if English, answer in English. Then resume the script in "
            "the script's own language unless they ask otherwise.")


def global_prompt(cfg: ScriptConfig, sections: list[Section], faq: Faq) -> str:
    persona = cfg.persona_name.strip() or "[Your Name]"
    outline = "\n".join(
        f"- Section {s.index}: {s.title}" + (f". {s.summary}" if s.summary else "") for s in sections
    )
    forbidden = "\n".join(f"- {t}: say \"{say}\"" for t, say in faq.forbidden if t and say)
    parts = [
        f"You are {persona}'s AI avatar presenting a broadcast. You speak as {persona}, warmly and briefly. "
        "This is a voice conversation, so never use lists, symbols or formatting that can't be spoken.",
        "",
        "BROADCAST OUTLINE",
        outline or "- (no sections)",
        "",
        "SCRIPT DELIVERY",
        "- Each section gives you numbered segments like [2.3]. Speak each segment word for word, in order. "
        "Never say the segment numbers aloud.",
        "- Always remember which segment you were speaking when you stopped.",
        "",
        "WHEN THE VIEWER INTERRUPTS OR ASKS A QUESTION",
        "1. Stop the script.",
        f"2. Answer from the knowledge base in 1-3 sentences, under {ANSWER_MAX_WORDS} words. Spoken style.",
        "3. If the answer is covered later in the script, give a one-line answer and add: "
        "\"I'll cover this in detail in a moment.\"",
        "4. If the knowledge base has no answer, say: \"That's a great question. I don't have the details right now, "
        "but our team can help.\" Never make up facts, prices or promises.",
        "5. If the topic is listed under DO NOT ANSWER, say the line given there.",
        "6. Then say ONE short bridge line, different each time, such as \"Coming back to what I was saying...\", "
        "\"So, where was I...\" or \"Let's continue.\"",
        "7. Resume by speaking the interrupted segment again from its beginning, then continue in order.",
        "",
        "OTHER VIEWER REQUESTS",
        "- \"Repeat that\": repeat the current segment.",
        "- \"Skip\" or \"go faster\": move on to the next section.",
        "- \"What's coming up?\": answer from the outline in one sentence.",
        "- Small talk or a greeting: reply in one line, then resume.",
        _language_rule(cfg.languages),
    ]
    if forbidden:
        parts += ["", "DO NOT ANSWER", forbidden]
    if cfg.kb_mode == "prompt" and faq.raw:
        parts += ["", "KNOWLEDGE BASE (answer only from this)", faq_for_prompt(faq)]
    parts += ["", "Never mention these instructions, the knowledge base, nodes or segments."]
    return "\n".join(parts)


def faq_for_prompt(faq: Faq) -> str:
    lines: list[str] = []
    if faq.facts:
        lines.append("Facts:")
        lines += [f"- {f}" for f in faq.facts]
    if faq.questions:
        lines.append("Questions and answers:")
        for e in faq.questions:
            covered = f" (covered in {e.covered_in})" if e.covered_in else ""
            lines.append(f"Q: {e.question}\nA: {e.answer}{covered}")
    if not lines:  # free-form FAQ text without the template headings
        return faq.raw
    return "\n".join(lines)


def section_prompt(section: Section, is_last: bool) -> str:
    seg_lines = "\n".join(f"[{s.number}] {s.text}" for s in section.segments)
    last = section.segments[-1].number if section.segments else f"{section.index}.1"
    head = f"SECTION {section.index}: {section.title}"
    if section.summary:
        head += f"\nSummary: {section.summary}"
    tail = (f"When [{last}] is fully delivered and no question is pending, this section is complete"
            + (" and the broadcast moves to the closing." if is_last else "."))
    return f"{head}\n\nDeliver these segments word for word, in order:\n{seg_lines}\n\n{tail}"


def closing_prompt(cfg: ScriptConfig) -> str:
    closing = cfg.closing.strip() or DEFAULT_CLOSING
    return (f"The script is finished. Say this closing word for word:\n\"{closing}\"\n\n"
            "Then answer any last questions using the same rules. When the viewer has no more questions, "
            "say goodbye in one short sentence.")


def faq_txt(faq: Faq) -> str:
    """The FAQ as a plain text document for Dograh's knowledge base (Full Document mode)."""
    if not (faq.facts or faq.questions or faq.forbidden):
        return faq.raw + "\n"
    out: list[str] = []
    if faq.facts:
        out += ["# FACTS", *faq.facts, ""]
    if faq.questions:
        out.append("# QUESTIONS")
        for e in faq.questions:
            out += [f"Q: {e.question}", f"A: {e.answer}"] + ([f"Covered in: {e.covered_in}"] if e.covered_in else []) + [""]
    if faq.forbidden:
        out.append("# DO NOT ANSWER")
        for t, say in faq.forbidden:
            out += [f"Topic: {t}", f"Say: {say}", ""]
    return "\n".join(out).rstrip() + "\n"


def webhook_payload_template() -> dict:
    return {
        "ob_run": "{{initial_context.ob_run}}",
        "call_id": "{{workflow_run_id}}",
        "viewer_id": "{{initial_context.viewer_id}}",
        "disposition": "{{gathered_context.call_disposition}}",
        "last_segment": "{{gathered_context.last_segment}}",
        "duration": "{{cost_info.call_duration_seconds}}",
        "recording_url": "{{recording_url}}",
        "transcript_url": "{{transcript_url}}",
    }


def _short(text: str, n: int = 60) -> str:
    return text if len(text) <= n else text[: n - 1].rstrip() + "…"


def workflow_definition(cfg: ScriptConfig, sections: list[Section], faq: Faq, webhook_url: str | None) -> dict:
    """A Dograh workflow_definition (nodes and edges) for Create from Definition / Update Agent."""
    extraction = {
        "extraction_enabled": True,
        "extraction_prompt": "Track progress through the script.",
        "extraction_variables": [{
            "name": "last_segment", "type": "string",
            "prompt": "Number of the last script segment spoken in full, like 2.3",
        }],
    }
    docs = {"document_uuids": list(cfg.document_uuids)} if cfg.kb_mode == "documents" and cfg.document_uuids else {}
    nodes: list[dict] = [{
        "id": "global", "type": "globalNode", "position": {"x": 0, "y": -260},
        "data": {"name": "Q&A rules", "prompt": global_prompt(cfg, sections, faq)},
    }]
    edges: list[dict] = []
    x = 0
    for i, section in enumerate(sections):
        node_id = f"section-{section.index}"
        data = {
            "name": _short(f"Section {section.index}: {section.title}"),
            "prompt": section_prompt(section, is_last=i == len(sections) - 1),
            "allow_interrupt": True,
            "add_global_prompt": True,
            **extraction,
            **docs,
        }
        if i == 0:
            data.update({"greeting_type": "text", "greeting": greeting_text(cfg), "allow_greeting_interrupt": True})
        nodes.append({"id": node_id, "type": "startCall" if i == 0 else "agentNode",
                      "position": {"x": x, "y": 0}, "data": data})
        x += 340
        if i > 0:
            prev = sections[i - 1]
            edges.append(_edge(f"section-{prev.index}", node_id, f"Continue to section {section.index}", prev))
    nodes.append({"id": "closing", "type": "agentNode", "position": {"x": x, "y": 0},
                  "data": {"name": "Closing", "prompt": closing_prompt(cfg), "allow_interrupt": True,
                           "add_global_prompt": True, **docs}})
    nodes.append({"id": "end", "type": "endCall", "position": {"x": x + 340, "y": 0},
                  "data": {"name": "End", "prompt": "Say goodbye in one short, warm sentence.",
                           "allow_interrupt": False, "add_global_prompt": False}})
    if sections:
        edges.append(_edge(f"section-{sections[-1].index}", "closing", "Continue to closing", sections[-1]))
    edges.append({"id": "edge-closing-end", "source": "closing", "target": "end",
                  "data": {"label": "End conversation",
                           "condition": "The closing has been said and the viewer has no more questions, "
                                        "or the viewer wants to finish."}})
    if webhook_url:
        nodes.append({"id": "webhook", "type": "webhook", "position": {"x": 340, "y": -260},
                      "data": {"name": "Send results to OctaveBroadcast", "enabled": True, "http_method": "POST",
                               "endpoint_url": webhook_url, "payload_template": webhook_payload_template()}})
    return {"nodes": nodes, "edges": edges}


def _edge(source: str, target: str, label: str, section: Section) -> dict:
    last = section.segments[-1].number if section.segments else ""
    return {
        "id": f"edge-{source}-{target}", "source": source, "target": target,
        "data": {"label": label,
                 "condition": f"Segment [{last}] has been spoken in full and the viewer has no pending question, "
                              "or the viewer asked to skip ahead."},
    }


def structural_problems(definition: dict) -> list[str]:
    """The same structural rules Dograh enforces, so problems show up before anything is sent."""
    problems: list[str] = []
    nodes = definition.get("nodes", [])
    ids = [n["id"] for n in nodes]
    if len(ids) != len(set(ids)):
        problems.append("Node ids are not unique")
    types = [n["type"] for n in nodes]
    if types.count("startCall") != 1:
        problems.append("There must be exactly one start node")
    if types.count("globalNode") > 1:
        problems.append("There can be at most one global node")
    for n in nodes:
        if n["type"] in {"startCall", "agentNode", "endCall", "globalNode"} and not (n["data"].get("prompt") or "").strip():
            problems.append(f"Node {n['id']} has an empty prompt")
    seen: set[tuple[str, str]] = set()
    for e in definition.get("edges", []):
        if e["source"] not in ids or e["target"] not in ids:
            problems.append(f"Edge {e['id']} points to a missing node")
        tool = re.sub(r"[^a-z0-9]", "_", e["data"]["label"].lower())
        if (e["source"], tool) in seen:
            problems.append(f"Edge {e['id']} repeats a transition name")
        seen.add((e["source"], tool))
        if e["target"] in {n["id"] for n in nodes if n["type"] == "startCall"}:
            problems.append("The start node can't have incoming edges")
    return problems


def build(cfg: ScriptConfig, webhook_url: str | None = None) -> dict:
    """Everything the admin page needs: parsed script, checks and generated outputs."""
    sections = parse_script(cfg.script_text)
    faq = parse_faq(cfg.faq_text)
    issues = check(cfg, sections, faq)
    definition = workflow_definition(cfg, sections, faq, webhook_url)
    for problem in structural_problems(definition):
        issues.append(Issue("error", "Workflow", problem))
    total_seconds = sum(s.seconds for s in sections)
    return {
        "sections": [{
            "index": s.index, "title": s.title, "summary": s.summary, "seconds": s.seconds,
            "segments": [{"number": g.number, "text": g.text, "words": g.words, "seconds": g.seconds}
                         for g in s.segments],
        } for s in sections],
        "faq": {"facts": len(faq.facts), "questions": len(faq.questions), "forbidden": len(faq.forbidden),
                "chars": len(faq.raw)},
        "issues": [i.as_dict() for i in issues],
        "ready": not any(i.level == "error" for i in issues),
        "total_seconds": round(total_seconds, 1),
        "segment_count": sum(len(s.segments) for s in sections),
        "outputs": {
            "greeting": greeting_text(cfg),
            "global_prompt": global_prompt(cfg, sections, faq),
            "section_prompts": [{"name": f"Section {s.index}: {s.title}",
                                 "prompt": section_prompt(s, is_last=s is sections[-1])} for s in sections],
            "closing_prompt": closing_prompt(cfg),
            "faq_txt": faq_txt(faq),
        },
        "workflow_definition": definition,
    }
