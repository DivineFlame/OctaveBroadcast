from app import scriptkit
from app.scriptkit import ScriptConfig, build, parse_faq, parse_script

SCRIPT = """# Section 1: Introduction
Summary: Who I am and what this covers.

[1.1] Namaste, I'm Manoj from Octave Consultancy. Welcome to this short broadcast about missed leads.
[1.2] Today I'll walk you through the problem, our answer, and the plans.
This line continues segment two.
[1.3] Feel free to ask a question at any time, and I'll pick up where I left off.

# Section 2: The problem
Summary: Why businesses lose leads.
Most small businesses miss calls after hours. Dr. Sharma's clinic lost forty leads last month. Nobody noticed until the month ended. This keeps happening in every city we work in, from Pune to Patna. The cost adds up quickly when you count every missed customer over a full year of business. Our research across two hundred businesses shows the same pattern again and again.

Customers now expect an answer within minutes, not days, whatever the hour is.
"""

FAQ = """# FACTS
Company: Octave Consultancy
# QUESTIONS
Q: How much does it cost?
A: Plans start at nine hundred ninety-nine rupees a month.
Covered in: Section 2
# DO NOT ANSWER
Topic: Discounts
Say: Our team handles custom pricing.
"""


def test_parse_marked_and_free_text():
    sections = parse_script(SCRIPT)
    assert [s.title for s in sections] == ["Introduction", "The problem"]
    assert sections[0].summary == "Who I am and what this covers."
    assert [g.number for g in sections[0].segments] == ["1.1", "1.2", "1.3"]
    assert sections[0].segments[1].text.endswith("This line continues segment two.")
    # Free text is packed by sentence; "Dr." does not end a sentence; paragraphs always break
    two = sections[1].segments
    assert len(two) == 2 and two[0].words <= scriptkit.SEGMENT_TARGET_WORDS
    assert "Dr. Sharma's clinic" in " ".join(g.text for g in two)
    assert two[-1].text.startswith("Customers now expect")


def test_long_paragraph_is_packed_by_sentence():
    sentence = "This sentence has exactly ten words in it for testing. "
    sections = parse_script("# Long\n" + sentence * 20)
    segs = sections[0].segments
    assert len(segs) == 3 and [g.words for g in segs] == [70, 70, 60]


def test_script_without_headings_and_hindi_sentences():
    sections = parse_script("नमस्ते, मैं मनोज हूँ। आज हम बात करेंगे।\n\nदूसरा भाग यहाँ है।")
    assert len(sections) == 1 and sections[0].title == "Script"
    assert [g.number for g in sections[0].segments] == ["1.1", "1.2"]


def test_faq_parsing():
    faq = parse_faq(FAQ)
    assert faq.facts == ["Company: Octave Consultancy"]
    assert faq.questions[0].covered_in == "Section 2"
    assert faq.forbidden == [("Discounts", "Our team handles custom pricing.")]
    assert "Topic: Discounts" in scriptkit.faq_txt(faq)


def test_checks_flag_rule_breaks():
    script = "# Pricing\nAnd it costs 999 rupees at www.example.com today.\n"
    faq = "Q: Hindi?\nA:\n"
    result = build(ScriptConfig(persona_name="", script_text=script, faq_text=faq, greeting="Hello there"))
    messages = " | ".join(f"{i['where']}: {i['message']}" for i in result["issues"])
    assert not result["ready"]
    for expected in ("Enter the name", "AI avatar", "Summary", "joining word", "digits", "web address", "no 'A:'"):
        assert expected in messages, expected


def test_unknown_template_variable_is_an_error():
    result = build(ScriptConfig(persona_name="M", script_text="# A\nSummary: s\nHello {{first_name}} welcome here today.\n"))
    assert any("{{first_name}}" in i["message"] and i["level"] == "error" for i in result["issues"])


def test_workflow_definition_shape():
    cfg = ScriptConfig(persona_name="Manoj", script_text=SCRIPT, faq_text=FAQ)
    result = build(cfg, "https://avatar.example.com/api/webhooks/dograh?token=t")
    assert result["ready"], result["issues"]
    wf = result["workflow_definition"]
    types = {n["id"]: n["type"] for n in wf["nodes"]}
    assert types == {"global": "globalNode", "section-1": "startCall", "section-2": "agentNode",
                     "closing": "agentNode", "end": "endCall", "webhook": "webhook"}
    start = next(n for n in wf["nodes"] if n["id"] == "section-1")["data"]
    assert start["greeting_type"] == "text" and "AI avatar of Manoj" in start["greeting"]
    assert start["allow_interrupt"] is True and start["extraction_variables"][0]["name"] == "last_segment"
    assert "[1.3]" in start["prompt"] and "word for word" in start["prompt"]
    glob = next(n for n in wf["nodes"] if n["id"] == "global")["data"]["prompt"]
    assert "KNOWLEDGE BASE" in glob and "nine hundred ninety-nine" in glob and "Discounts" in glob
    assert "Section 2: The problem. Why businesses lose leads." in glob
    assert [(e["source"], e["target"]) for e in wf["edges"]] == [
        ("section-1", "section-2"), ("section-2", "closing"), ("closing", "end")]
    assert "[1.3]" in wf["edges"][0]["data"]["condition"]
    hook = next(n for n in wf["nodes"] if n["id"] == "webhook")["data"]
    assert hook["payload_template"]["ob_run"] == "{{initial_context.ob_run}}"
    assert scriptkit.structural_problems(wf) == []


def test_documents_mode_attaches_ids_and_leaves_faq_out_of_prompt():
    cfg = ScriptConfig(persona_name="M", script_text=SCRIPT, faq_text=FAQ, kb_mode="documents",
                       document_uuids=["3f1c2e9a-1111-2222-3333-444455556666"])
    wf = build(cfg)["workflow_definition"]
    sections = [n for n in wf["nodes"] if n["id"].startswith("section-")]
    assert all(n["data"]["document_uuids"] == cfg.document_uuids for n in sections)
    glob = next(n for n in wf["nodes"] if n["id"] == "global")["data"]["prompt"]
    assert "KNOWLEDGE BASE" not in glob and not any(n["type"] == "webhook" for n in wf["nodes"])
