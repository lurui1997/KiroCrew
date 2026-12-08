"""Own decision-request egress scrubbing."""

from __future__ import annotations

import logging
import re
from dataclasses import replace
from typing import Any

from kiro_crew import credential_patterns as _cred
from kiro_crew.config.sections import DECISION_PROVIDER_MODEL_DEFAULT
from kiro_crew.decisions.types import Question, is_model_id, question_texts

logger = logging.getLogger("kiro_crew.decisions.gate")

ERROR_SCRUBBED_CREDENTIAL = "scrubbed:credential"
ERROR_SCRUBBED_URL = "scrubbed:exfiltration-url"
ERROR_SCRUBBED_SCAN_FAILED = "scrubbed:scan-failed"
#: The unclipped text was longer than :data:`MAX_UNCLIPPED_SCAN_CHARS`, so it was
#: not scanned. Its own category so a long paste never reads as a scanner fault.
ERROR_SCRUBBED_SCAN_BOUND = "scrubbed:scan-bound"
#: ``provider.model`` is not a model id (``types.MODEL_ID_RE``). The field is in
#: the agent-writable config and goes on the wire verbatim, so anything but a
#: short identifier is refused as an egress channel, not sent as a model name.
ERROR_SCRUBBED_MODEL = "scrubbed:provider-model"

#: The categories that mean nothing was sent; a row's ``scrubbed`` flag is
#: membership here rather than a prefix match.
SCRUB_ERRORS = (
    ERROR_SCRUBBED_CREDENTIAL,
    ERROR_SCRUBBED_URL,
    ERROR_SCRUBBED_SCAN_FAILED,
    ERROR_SCRUBBED_SCAN_BOUND,
    ERROR_SCRUBBED_MODEL,
)

#: Longest *unclipped* text the scrub reads (see :func:`decide`). A point clips its
#: excerpt at a few thousand characters; this leaves room past that clip for a
#: credential that starts inside it, a PEM block included. Longer text refuses:
#: any cut of the scan can leave a credential's anchor past the cut.
MAX_UNCLIPPED_SCAN_CHARS = 8192

#: Credential spellings refused locally, before the canonical scanner. Compiled
#: here because ``credential_patterns`` exports pattern SOURCE strings. This is the
#: scrubber-side AWS spelling, not the wider redaction one, and not the whole of
#: the scrub: ``VENDOR_TOKEN_PATTERNS`` carries a generic ``sk-`` form that
#: ``redact_credentials`` does not, which is why both run. The shape-only JWT
#: spelling is left to ``redact_credentials``, which counts a hit only when its
#: header is a JSON object, so a state naming ``honeyJar.atlassian.net`` passes.
_CREDENTIAL_RE = re.compile(
    "|".join([_cred.AWS_KEY_ID] + [frag for _label, frag in _cred.VENDOR_TOKEN_PATTERNS])
)


def _scan_text(state: dict | str, questions: list[Question], model: str = "") -> str:
    """Everything the scrub must clear, as one string.

    The questions and the provider model id are scanned alongside the state
    because they leave the machine in the same request: "the state was clean" says
    nothing about the rubric sent with it, and ``provider.model`` comes from the
    agent-writable config. A ``dict`` is rendered with ``json.dumps`` rather than
    ``str()``, which can elide content behind a ``__repr__`` -- rendering the way
    the wire will is what makes the scan see what the wire sees.
    """
    if isinstance(state, str):
        rendered = state
    else:
        import json

        try:
            rendered = json.dumps(state, ensure_ascii=False, default=str)
        except (TypeError, ValueError):
            rendered = repr(state)
    parts = [rendered, model]
    for question in questions:
        parts.extend(question_texts(question))
    return "\n".join(parts)


def scrub_reason(
    state: dict | str,
    questions: list[Question],
    *,
    model: str = DECISION_PROVIDER_MODEL_DEFAULT,
    unclipped: str = "",
) -> str | None:
    """A :data:`SCRUB_ERRORS` category, or ``None`` when the request may be sent.

    The model id (agent-writable config) is bounded to an identifier first. Then the
    local regex, then both canonical scanners over state, questions and model; any
    warning, or a scanner that fails, refuses the whole request. The reason is a
    category, never the matched text, which would put the credential into the log.

    *unclipped* is scanned but never sent: the text a point clipped to build *state*,
    since a credential cut in half matches no pattern yet would still go on the wire.
    Text longer than :data:`MAX_UNCLIPPED_SCAN_CHARS` refuses unread.
    """
    if not is_model_id(model):
        return ERROR_SCRUBBED_MODEL
    if len(unclipped) > MAX_UNCLIPPED_SCAN_CHARS:
        return ERROR_SCRUBBED_SCAN_BOUND
    text = _scan_text(state, questions, model) + "\n" + unclipped
    if _CREDENTIAL_RE.search(text) is not None:
        return ERROR_SCRUBBED_CREDENTIAL
    try:
        from kiro_crew.security.redaction import redact_credentials

        _cleaned, warnings = redact_credentials(text)
    except Exception:
        logger.warning("decisions: credential scan failed; refusing the state")
        return ERROR_SCRUBBED_SCAN_FAILED
    if warnings:
        return ERROR_SCRUBBED_CREDENTIAL
    try:
        # The blocking scan, not the redaction pass: a URL is judged here, never rewritten.
        from kiro_crew.security import scan_exfiltration_urls

        flagged = scan_exfiltration_urls(text)
    except Exception:
        logger.warning("decisions: exfiltration URL scan failed; refusing the state")
        return ERROR_SCRUBBED_SCAN_FAILED
    return ERROR_SCRUBBED_URL if flagged else None


def _encodable(state: dict | str, questions: list[Question]) -> tuple[dict | str, list[Question]]:
    """The request with no half of a surrogate pair in it (``credential_cut.well_formed``).

    A request body is UTF-8, which cannot hold one, so one such character in a page's
    text, a turn or a skill's name would fail the whole decision. A request with none,
    which is nearly every one, is returned as it is."""
    import json

    from kiro_crew.credential_cut import each_string, well_formed

    texts = [json.dumps(state, ensure_ascii=False, default=str)]
    texts += [text for question in questions for text in question_texts(question)]
    if all(well_formed(text) is text for text in texts):
        return state, questions

    def fixed(value: Any) -> Any:
        # A question's option and its rubric keep one name, so no alias here.
        if isinstance(value, dict):
            return {fixed(k): fixed(v) for k, v in value.items()}
        if isinstance(value, list):
            return [fixed(v) for v in value]
        return well_formed(value) if isinstance(value, str) else value

    rebuilt = [replace(q, **{k: fixed(v) for k, v in vars(q).items()}) for q in questions]
    return each_string(state, well_formed), rebuilt
