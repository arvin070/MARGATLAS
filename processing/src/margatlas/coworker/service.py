"""One question -> guard -> interpretation -> one allow-listed tool -> grounded answer with citations."""

from __future__ import annotations

from dataclasses import asdict

from pydantic import ValidationError

from .answer import UngroundedAnswer, compose_with_values
from .interpret import Interpretation, RuleInterpreter, guard, language_of
from .tools import TOOLS, ToolContext


def ask(ctx: ToolContext, question: str, survey_id: str | None = None, interpreter=None) -> dict:
    interpreter = interpreter or RuleInterpreter()
    out: dict = {
        "question": question,
        "refused": False,
        "answer_markdown": "",
        "citations": [],
        "tool_call": None,
        "interpretation": None,
        "data_status": [],
        "uncertainty_notes": [],
    }
    lang = language_of(question)
    out["language"] = lang
    why = guard(question)
    if why:
        prefix = "இதற்குப் பதிலளிக்க இயலாது" if lang == "ta" else "I can't do that"
        out |= {"refused": True, "answer_markdown": f"{prefix}: {why}"}
        return out
    it: Interpretation = interpreter.interpret(question, survey_id)
    out["interpretation"] = {
        "tool": it.tool,
        "params": it.params,
        "interpreter": it.interpreter,
        "confidence": it.confidence,
        "explanation": it.explanation,
    }
    if it.tool is None or (it.clarification and it.tool == "list_surveys" and "recommendation" in it.explanation):
        out["answer_markdown"] = it.clarification or "I did not understand the question."
        out["clarification_needed"] = True
        return out
    tool = TOOLS[it.tool]  # interpreters only ever name allow-listed tools
    try:
        params = tool.params.model_validate(it.params)
    except ValidationError as e:
        out["answer_markdown"] = f"I could not use the question's parameters: {e.errors()[0]['msg']}."
        out["clarification_needed"] = True
        return out
    res = tool.fn(ctx, params)
    res.language = lang
    out["tool_call"] = {"tool": tool.name, "params": params.model_dump()}
    values: set[str] = set()
    try:
        text, values = compose_with_values(res)
    except UngroundedAnswer:  # defensive: show the records instead of a sentence that could mislead
        text = (
            "The answer could not be verified against the records, so it is withheld; the cited records are listed "
            "below for inspection."
        )
    out["answer_markdown"] = text
    out["citations"] = [asdict(c) for c in res.citations]
    out["data_status"] = sorted(res.data_status)
    out["uncertainty_notes"] = res.notes
    out["empty_reason"] = res.empty_reason
    out["grounded_values"] = sorted(values)  # every number in the answer is one of these (taken from the records)
    return out
