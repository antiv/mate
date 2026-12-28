"""
Rules on a tool call's arguments: the "rules" of require_confirmation (approval_config.py).

    "rules": {"issue_refund": [
        {"when": "amount > 100", "then": "ask"},
        {"when": "currency not in ['EUR', 'RSD']", "then": "refuse", "reason": "Only EUR and RSD"}
    ]}

A condition is a small language, parsed into a tree when the agent is saved and when
it is loaded; it is never run as code:

- a field of the call's arguments, by name, or a.b for a field of an object;
- literals: numbers, 'strings' or "strings", true/false/null (or True/False/None),
  and lists of them, [1, 2];
- comparisons: == != < <= > >=, in and not in (a list, or a string's text);
- and, or, not, and parentheses.

A call's outcome is the strictest of its tool's rules (decide): refuse, then ask, then
run. A rule that can't be told true or false asks, whatever its outcome: a field it
names is missing, or a value has the wrong type, or is NaN or infinite. A tool also
listed in "tools" asks when no rule matches; otherwise it runs.

Text is compared ignoring case, surrounding space, invisible format characters and
look-alike forms (NFKC: fullwidth "ＲＵ" is "ru"); < and > compare it as it is. A text
looked for "in" a field that holds a list asks when no item equals it but an item
contains it: such a field is often a string or a list of strings.
"""

import ast
import math
import unicodedata
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Tuple

RUN = "run"
ASK = "ask"
REFUSE = "refuse"
OUTCOMES = (ASK, REFUSE)  # what a rule may give
_STRICTNESS = {RUN: 0, ASK: 1, REFUSE: 2}

MAX_CONDITION_CHARS = 500
MAX_REASON_CHARS = 300
MAX_RULES_PER_TOOL = 50
_MAX_DEPTH = 32
_LITERAL_NAMES = {"true": True, "false": False, "null": None}

_COMPARISONS = {ast.Eq: "==", ast.NotEq: "!=", ast.Lt: "<", ast.LtE: "<=", ast.Gt: ">",
                ast.GtE: ">=", ast.In: "in", ast.NotIn: "not in"}

# The tree: ("field", (name, ...)), ("value", literal), ("list", (literal, ...)),
# ("compare", op, left, right), ("and", (node, ...)), ("or", (node, ...)), ("not", node)
Node = Tuple[Any, ...]


class ConditionError(ValueError):
    """A condition that is not in the language; its message says where."""


class _Undecided(Exception):
    """A rule that can't be told true or false for this call."""


def _literal(node: ast.AST) -> Tuple[bool, Any]:
    """(True, value) for a literal the language has, else (False, None)."""
    if isinstance(node, ast.Constant) and (node.value is None or isinstance(node.value, (bool, int, float, str))):
        return True, node.value
    if isinstance(node, ast.Name) and node.id in _LITERAL_NAMES:
        return True, _LITERAL_NAMES[node.id]
    if (isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.USub) and isinstance(node.operand, ast.Constant)
            and isinstance(node.operand.value, (int, float)) and not isinstance(node.operand.value, bool)):
        return True, -node.operand.value
    return False, None


def _field(node: ast.AST) -> Optional[Tuple[str, ...]]:
    """The path of a field (amount, customer.country), or None."""
    if isinstance(node, ast.Name) and node.id not in _LITERAL_NAMES:
        return (node.id,)
    if isinstance(node, ast.Attribute):
        parent = _field(node.value)
        return parent + (node.attr,) if parent else None
    return None


def _operand(node: ast.AST) -> Node:
    path = _field(node)
    if path:
        return ("field", path)
    is_literal, value = _literal(node)
    if is_literal:
        return ("value", value)
    if isinstance(node, (ast.List, ast.Tuple)):
        items = []
        for item in node.elts:
            is_literal, value = _literal(item)
            if not is_literal:
                raise ConditionError("a list holds only numbers, strings, true, false and null")
            items.append(value)
        return ("list", tuple(items))
    raise ConditionError(f"{_shown(node)} is not a field, a value or a list")


def _shown(node: ast.AST) -> str:
    try:
        return f"'{ast.unparse(node)}'"
    except Exception:
        return "an expression"


def _tree(node: ast.AST, depth: int = 0) -> Node:
    if depth > _MAX_DEPTH:
        raise ConditionError("the condition is nested too deeply")
    if isinstance(node, ast.BoolOp):
        return ("and" if isinstance(node.op, ast.And) else "or",
                tuple(_tree(value, depth + 1) for value in node.values))
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.Not):
        return ("not", _tree(node.operand, depth + 1))
    if isinstance(node, ast.Compare):
        operands = [_operand(node.left)] + [_operand(c) for c in node.comparators]
        parts = []
        for op, left, right in zip(node.ops, operands, operands[1:]):
            if type(op) not in _COMPARISONS:
                raise ConditionError(f"{_shown(node)}: use == != < <= > >= in or not in")
            name = _COMPARISONS[type(op)]
            if name in ("in", "not in"):
                if left[0] == "list":
                    raise ConditionError(f"{_shown(node)}: the left of '{name}' is one value, not a list")
                if right[0] == "value" and not isinstance(right[1], str):
                    raise ConditionError(f"{_shown(node)}: the right of '{name}' is a list, a string or a field")
            elif "list" in (left[0], right[0]):
                raise ConditionError(f"{_shown(node)}: a list can only be on the right of 'in' or 'not in'")
            parts.append(("compare", name, left, right))
        return parts[0] if len(parts) == 1 else ("and", tuple(parts))
    path = _field(node)
    if path:
        # A field on its own: a true/false argument
        return ("field", path)
    raise ConditionError(f"{_shown(node)} is not a condition: compare a field, or join conditions "
                         "with and, or, not")


def parse_condition(text: Any) -> Node:
    """The tree of a condition; ConditionError when it is not in the language."""
    if not isinstance(text, str) or not text.strip():
        raise ConditionError("the condition is empty")
    if len(text) > MAX_CONDITION_CHARS:
        raise ConditionError(f"the condition is longer than {MAX_CONDITION_CHARS} characters")
    try:
        expression = ast.parse(text.strip(), mode="eval")
    except SyntaxError as e:
        at = f" at column {e.offset}" if e.offset else ""
        raise ConditionError(f"it can't be read{at}: {e.msg}") from None
    except (ValueError, RecursionError, MemoryError):
        raise ConditionError("it can't be read") from None
    return _tree(expression.body)


def _value(node: Node, args: Dict[str, Any]) -> Any:
    kind = node[0]
    if kind == "value":
        return node[1]
    if kind == "list":
        return list(node[1])
    value: Any = args
    for name in node[1]:
        if not isinstance(value, dict) or name not in value:
            raise _Undecided(f"{'.'.join(node[1])} is missing")
        value = value[name]
    return value


def _kind(value: Any) -> str:
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "bool"
    if isinstance(value, (int, float)):
        # NaN and infinity compare false with everything: a rule on them is undecided
        return "number" if math.isfinite(value) else "other"
    if isinstance(value, str):
        return "string"
    return "other"


def _text(value: Any) -> Any:
    """A string as rules compare it: look-alike forms folded (NFKC), invisible format
    characters dropped, case ignored and surrounding space trimmed. Other values as
    they are."""
    if not isinstance(value, str):
        return value
    folded = unicodedata.normalize("NFKC", value)
    return "".join(c for c in folded if unicodedata.category(c) != "Cf").casefold().strip()


def _compare(op: str, left: Any, right: Any, right_is_field: bool = False) -> bool:
    if op in ("in", "not in"):
        if isinstance(right, str):
            if not isinstance(left, str):
                raise _Undecided("only a string is looked for in a string")
            found = _text(left) in _text(right)
        elif isinstance(right, list):
            kinds = {_kind(item) for item in right}
            if _kind(left) not in kinds or _kind(left) == "other":
                raise _Undecided("the value is not of the list's type")
            found = any(_kind(item) == _kind(left) and _text(item) == _text(left) for item in right)
            if (not found and right_is_field and isinstance(left, str)
                    and any(isinstance(item, str) and _text(left) in _text(item) for item in right)):
                # A field that may be a string or a list of them: a part of an item may
                # be what the rule looks for
                raise _Undecided("the field is a list, and an item holds the text")
        else:
            raise _Undecided("the right of 'in' is not a list or a string")
        return found if op == "in" else not found
    kind = _kind(left)
    if kind == "other" or kind != _kind(right):
        raise _Undecided("the values are of different types")
    if op == "==":
        return _text(left) == _text(right)
    if op == "!=":
        return _text(left) != _text(right)
    if kind not in ("number", "string"):
        raise _Undecided(f"'{op}' compares numbers or strings")
    return {"<": left < right, "<=": left <= right, ">": left > right, ">=": left >= right}[op]


def evaluate(node: Node, args: Dict[str, Any]) -> bool:
    """Whether the condition holds for the arguments. Every part is evaluated, so a
    missing field or a wrong type anywhere leaves it undecided (_Undecided)."""
    kind = node[0]
    if kind in ("and", "or"):
        results = [evaluate(child, args) for child in node[1]]
        return all(results) if kind == "and" else any(results)
    if kind == "not":
        return not evaluate(node[1], args)
    if kind == "compare":
        return _compare(node[1], _value(node[2], args), _value(node[3], args),
                        right_is_field=node[3][0] == "field")
    value = _value(node, args)
    if not isinstance(value, bool):
        raise _Undecided(f"{'.'.join(node[1])} is not true or false")
    return value


@dataclass
class Rule:
    when: str
    then: str
    reason: Optional[str] = None
    # None: the rule doesn't parse, and asks (a value saved before validation)
    node: Optional[Node] = None


@dataclass
class Decision:
    outcome: str                  # run, ask or refuse
    rule: Optional[Rule] = None   # the rule that gave it; None for the tool's default
    why: Optional[str] = None     # for ask: why the rule couldn't be decided, if so


def read_rule(raw: Any) -> Rule:
    """A rule as saved; one that doesn't validate asks (node None)."""
    if not isinstance(raw, dict):
        return Rule(when=str(raw), then=ASK)
    when, then, reason = raw.get("when"), raw.get("then"), raw.get("reason")
    rule = Rule(when=when if isinstance(when, str) else "", then=then if then in OUTCOMES else ASK,
                reason=reason if isinstance(reason, str) and reason.strip() else None)
    if then not in OUTCOMES:
        return rule
    try:
        rule.node = parse_condition(when)
    except ConditionError:
        rule.then = ASK
    return rule


def rule_errors(raw: Any, where: str) -> List[str]:
    """What is wrong with a saved rule, each message starting with where; [] when fine."""
    if not isinstance(raw, dict):
        return [f"{where} must be an object with when and then"]
    errors = []
    unknown = sorted(set(raw) - {"when", "then", "reason"})
    if unknown:
        errors.append(f"{where}: unknown field(s) {', '.join(unknown)}; expected when, then, reason")
    try:
        parse_condition(raw.get("when"))
    except ConditionError as e:
        errors.append(f"{where}.when: {e}")
    if raw.get("then") not in OUTCOMES:
        errors.append(f"{where}.then must be {' or '.join(OUTCOMES)}")
    reason = raw.get("reason")
    if reason is not None and (not isinstance(reason, str) or len(reason) > MAX_REASON_CHARS):
        errors.append(f"{where}.reason must be text of at most {MAX_REASON_CHARS} characters")
    return errors


def refusal(tool_name: str, decision: Decision) -> str:
    """What the agent is told of a refused call: the rule's reason, not its condition."""
    why = decision.rule.reason if decision.rule and decision.rule.reason else "a rule on its arguments refuses it"
    return (f"The call of {tool_name} was refused and did not run: {why}. "
            "Do not retry it with these arguments unless the user changes them.")


def rejection(tool_name: str) -> str:
    """What the agent is told of a call the person rejected."""
    return f"The user rejected the execution of '{tool_name}'. Do not retry unless asked."


def ask_hint(tool_name: str, decision: Decision, account: Optional[Dict[str, str]] = None) -> str:
    """The hint of the confirmation a rule asks for: its reason, or that a rule asks.
    account: for a tool that acts in an account the person connected, whose service."""
    if account:
        return f"{ask_hint(tool_name, decision)} It runs in the connected account at {account['host']}."
    if decision.rule is None:
        return f"Please approve or reject the execution of '{tool_name}'."
    if decision.why:
        return (f"Approve or reject '{tool_name}': a rule on its arguments couldn't be checked, "
                "as an argument it needs is missing or of another type.")
    if decision.rule.reason:
        return f"Approve or reject '{tool_name}': {decision.rule.reason}"
    return f"Approve or reject '{tool_name}': a rule on its arguments asks for approval."


# The key of the confirmation payload that says why a call asks (ask_detail)
ASK_DETAIL_KEY = "mateAsk"


def ask_detail(decision: Decision, account: Optional[Dict[str, str]] = None) -> Dict[str, Any]:
    """Why a call asks, for a client to show beside the card: {"by": "rule"}, with the
    rule's "reason" when it has one, or "undecided": true when it couldn't be checked;
    {"by": "tool"} for a tool that asks on every call. With "account" for a tool that acts
    in an account the person connected: {"host", "server_id"}. Never the rule's condition,
    as the hint never has it (ask_hint)."""
    if account:
        return {**ask_detail(decision), "account": account}
    if decision.rule is None:
        return {"by": "tool"}
    if decision.why:
        return {"by": "rule", "undecided": True}
    if decision.rule.reason:
        return {"by": "rule", "reason": decision.rule.reason}
    return {"by": "rule"}


def decide(rules: List[Rule], args: Any, listed: bool = False) -> Decision:
    """The outcome of a call with these arguments: the strictest its rules give. listed:
    the tool is in "tools" as well, so a call no rule matches asks rather than runs."""
    best = Decision(ASK if listed else RUN)
    for rule in rules:
        if rule.node is None:
            found = Decision(ASK, rule, "the rule is not valid")
        else:
            try:
                matched = evaluate(rule.node, args if isinstance(args, dict) else {})
                found = Decision(rule.then, rule) if matched else None
            except _Undecided as e:
                found = Decision(ASK, rule, str(e))
            except Exception:
                found = Decision(ASK, rule, "the rule could not be evaluated")
        if found and (_STRICTNESS[found.outcome] > _STRICTNESS[best.outcome]
                      or _STRICTNESS[found.outcome] == _STRICTNESS[best.outcome] and best.rule is None):
            best = found
    return best
