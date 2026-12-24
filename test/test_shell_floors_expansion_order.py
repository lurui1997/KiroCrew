"""The always-on rm floor and self floors read a word the way bash expands it.

bash expands a brace group first, then substitutions, and a case-insensitive file system
runs ``RM`` as ``rm``. So a glued substitution that prints nothing (``$HOME$()``), a brace
group (``{~,}``) or an upper-case program word passes no floor its plain spelling meets.
Each shape below is paired with that plain spelling, judged by the floors alone.
"""

from __future__ import annotations

import pytest

from kiro_crew import security
from kiro_crew.security import shell_normalizer


def _rule(command: str, **kwargs: object) -> "str | None":
    refusal = security.is_denied(command, denied_regexes=[], **kwargs)
    return None if refusal is None else refusal.splitlines()[0].rsplit(": ", 1)[-1]


_HOME = "local-destructive-rm-wipe-home"
_ROOT = "local-destructive-rm-wipe-root"


@pytest.mark.parametrize(
    ("shape", "plain", "rule"),
    [
        # a glued substitution that may print nothing
        ("rm -rf ~/$()", "rm -rf ~/", _HOME),
        ("rm -rf $HOME$()", "rm -rf $HOME", _HOME),
        ('rm -rf "$HOME"$()', 'rm -rf "$HOME"', _HOME),
        ("rm -rf $HOME/$(true)", "rm -rf $HOME/", _HOME),
        ("rm -rf ~/*$()", "rm -rf ~/*", _HOME),
        ("rm -rf /*$()", "rm -rf /*", _ROOT),
        ("rm -rf ~$(true)", "rm -rf ~", _HOME),
        ("r$()m -rf ~", "rm -rf ~", _HOME),
        ("rm -r$()f ~", "rm -rf ~", _HOME),
        # a substitution that prints the target
        ("rm -rf $(echo ~)", "rm -rf ~", _HOME),
        ("rm -rf `echo /`", "rm -rf /", _ROOT),
        # a brace group
        ("rm -rf {~,}", "rm -rf ~", _HOME),
        ("rm -rf {~,}/", "rm -rf ~/", _HOME),
        ("rm -rf {/,}*", "rm -rf /*", _ROOT),
        ("r{m,} -rf ~", "rm -rf ~", _HOME),
        # case
        ("RM -rf ~", "rm -rf ~", _HOME),
        ("RM -rf /", "rm -rf /", _ROOT),
        ("/bin/RM -rf ~", "/bin/rm -rf ~", _HOME),
        ("SUDO rm -rf ~", "sudo rm -rf ~", _HOME),
        ("bash -c 'RM -rf ~'", "bash -c 'rm -rf ~'", _HOME),
    ],
)
def test_the_rm_floor_reads_the_expanded_word(shape, plain, rule):
    assert _rule(plain) == rule
    assert _rule(shape) == rule, shape


@pytest.mark.parametrize(
    ("shape", "plain", "rule"),
    [
        ("kirocrew restart$()", "kirocrew restart", "self-protection-restart"),
        ("kirocrew {restart,}", "kirocrew restart", "self-protection-restart"),
        ("kirocrew re{start,}", "kirocrew restart", "self-protection-restart"),
        ("kirocrew stop$()", "kirocrew stop", "self-protection-stop"),
        ("kirocrew update$()", "kirocrew update", "self-protection-update"),
        (
            "kirocrew gateway restart$()",
            "kirocrew gateway restart",
            "self-protection-gateway-restart",
        ),
        ("kirocrew cron remove$() x", "kirocrew cron remove x", "self-protection-cron-remove"),
        ("bash -c 'kirocrew restart$()'", "bash -c 'kirocrew restart'", "self-protection-restart"),
        ("nohup kirocrew stop$() &", "nohup kirocrew stop &", "self-protection-stop"),
        ("kill $(pidof kiro{,}crew)", "kill $(pidof kirocrew)", "self-protection-kill"),
        ("kill $(pgrep -f kiro{c..c}rew)", "kill $(pgrep -f kirocrew)", "self-protection-kill"),
        ("pkill -f kiro{c..c}rew", "pkill -f kirocrew", "self-protection-kill"),
    ],
)
def test_the_self_floors_read_the_expanded_word(shape, plain, rule):
    assert _rule_default(plain) == rule
    assert _rule_default(shape) == rule, shape


def _rule_default(command: str) -> "str | None":
    """The self-protection kill floor is row-backed, so it is judged with the shipped rows."""
    refusal = security.is_denied(command)
    if refusal is None:
        return None
    for line in refusal.splitlines():
        if line.startswith("Refusal diagnostic: rule="):
            return line.split("rule=", 1)[1].split()[0]
    return refusal.splitlines()[0].rsplit(": ", 1)[-1]


def test_an_empty_substitution_goes_before_the_wrapper_strip():
    assert shell_normalizer._normalize_operand("restart$()") == "restart"
    assert shell_normalizer._normalize_operand("'restart$()'") == "restart"
    assert shell_normalizer._normalize_operand("(restart)") == "restart"


@pytest.mark.parametrize(
    "command",
    [
        # a substitution that is a word of its own, or inside double quotes, is a real path
        "rm -rf $(mktemp -d)",
        "rm -rf $(go env GOCACHE)/*",
        "rm -rf `go env GOMODCACHE`/*",
        "rm -rf $(pip cache dir)/*",
        'rm -rf $(cygpath -u "$TEMP")/*',
        "rm -rf $(printf '%s/.cache' ~)",
        # a quoted or escaped brace is literal
        "rm -rf '/{,archive}'",
        "rm -rf \\{~,}",
        "SUDO -l rm -rf ~",
        "x=`git -C r rev-parse HEAD` || exit 1; rm -rf ./build",
        'rm -rf "$(go env GOCACHE)"/*',
        'rm -rf "$HOME/$(basename "$PWD")"',
        "rm -rf ~/{a,b}",
        "rm -rf {a,b}",
        "echo {restart,}",
        "kirocrew {status,}",
        "kirocrew status$()",
        "RM -rf ./build",
    ],
)
def test_a_command_the_plain_spelling_allows_stays_allowed(command):
    assert _rule(command) is None, command
