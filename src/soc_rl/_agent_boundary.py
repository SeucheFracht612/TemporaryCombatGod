"""Sanitized in-process boundaries for policy-facing Python callbacks.

This module reduces accidental disclosure through propagated exception graphs.  It
is not a Python sandbox: code running in the same interpreter can deliberately use
reflection, frame inspection, garbage-collector APIs, or private attributes.
"""

from __future__ import annotations

import traceback
from collections.abc import Callable
from functools import wraps
from typing import Any, ParamSpec, TypeVar, cast


AGENT_CALLBACK_ERROR_SCHEMA = "soc-agent-callback-error/1"
POLICY_ENVIRONMENT_ERROR_SCHEMA = "soc-policy-environment-error/1"
AGENT_CALLBACK_KINDS = frozenset(
    {
        "action_codec_decode",
        "action_codec_mask",
        "benchmark_policy_factory",
        "decision_agent",
        "observation_encoder",
        "reward_function",
        "target_selector",
    }
)
POLICY_ENVIRONMENT_OPERATIONS = frozenset(
    {
        "legal_actions",
        "observe",
        "step",
    }
)

_P = ParamSpec("_P")
_R = TypeVar("_R")


class _SanitizedAgentError:
    """Marker implemented by errors that can be safely recreated at a boundary."""

    def _sanitized_copy(self) -> BaseException:
        raise NotImplementedError


class AgentCallbackError(RuntimeError, _SanitizedAgentError):
    """A policy-facing callback failed; its original details were discarded."""

    schema = AGENT_CALLBACK_ERROR_SCHEMA

    def __init__(self, callback_kind: str) -> None:
        if callback_kind not in AGENT_CALLBACK_KINDS:
            raise ValueError("unsupported agent callback kind")
        self.callback_kind = callback_kind
        super().__init__(
            f"agent callback failed ({callback_kind}); details redacted"
        )

    def _sanitized_copy(self) -> "AgentCallbackError":
        return AgentCallbackError(self.callback_kind)


class PolicyEnvironmentError(RuntimeError, _SanitizedAgentError):
    """A policy-facade operation failed; engine details were discarded."""

    schema = POLICY_ENVIRONMENT_ERROR_SCHEMA

    def __init__(self, operation: str) -> None:
        if operation not in POLICY_ENVIRONMENT_OPERATIONS:
            raise ValueError("unsupported policy environment operation")
        self.operation = operation
        super().__init__(
            f"policy environment operation failed ({operation}); details redacted"
        )

    def _sanitized_copy(self) -> "PolicyEnvironmentError":
        return PolicyEnvironmentError(self.operation)


class _AgentCallbackSignal(BaseException):
    """Private, already-sanitized unwind signal caught by a public boundary."""

    def __init__(self, callback_kind: str) -> None:
        self.callback_kind = callback_kind
        super().__init__(callback_kind)


def _scrub_exception(error: BaseException) -> None:
    """Sever traceback/context graphs and ordinary exception-owned payloads.

    Callback code may retain the same exception object that it raises.  Scrubbing
    therefore mutates that original object as well as every nested cause, context,
    and exception-group member.  This is best-effort hardening for trusted
    in-process extensions, not protection from a malicious custom ``__repr__`` or
    other same-process introspection.
    """

    pending: list[BaseException] = [error]
    seen: set[int] = set()
    while pending:
        current = pending.pop()
        identity = id(current)
        if identity in seen:
            continue
        seen.add(identity)

        cause = current.__cause__
        context = current.__context__
        if cause is not None:
            pending.append(cause)
        if context is not None:
            pending.append(context)
        if isinstance(current, BaseExceptionGroup):
            pending.extend(current.exceptions)

        retained_traceback = current.__traceback__
        if retained_traceback is not None:
            traceback.clear_frames(retained_traceback)
        current.__traceback__ = None
        current.__cause__ = None
        current.__context__ = None
        current.__suppress_context__ = True
        try:
            vars(current).clear()
        except TypeError:
            pass
        try:
            current.args = ("agent callback details redacted",)
        except (AttributeError, TypeError):
            pass


def _invoke_agent_callback(
    callback_kind: str,
    callback: Callable[..., _R],
    /,
    *args: Any,
    **kwargs: Any,
) -> _R:
    """Invoke trusted extension code and convert failures to a private signal."""

    if callback_kind not in AGENT_CALLBACK_KINDS:
        raise ValueError("unsupported agent callback kind")
    failed = False
    try:
        return callback(*args, **kwargs)
    except (KeyboardInterrupt, SystemExit):
        raise
    except BaseException as error:
        if _contains_process_control(error):
            raise
        _scrub_exception(error)
        failed = True

    # Do not raise while the original exception is the active context.  Also drop
    # callback arguments before the signal gains a traceback through this frame.
    callback = cast(Callable[..., _R], _unreachable_callback)
    args = ()
    kwargs = {}
    if failed:
        raise _AgentCallbackSignal(callback_kind) from None
    raise AssertionError("unreachable callback boundary state")


def _unreachable_callback(*args: Any, **kwargs: Any) -> Any:
    raise AssertionError("unreachable callback placeholder")


def _contains_process_control(error: BaseException) -> bool:
    """Return whether a nested base-exception group contains an exit signal."""

    pending: list[BaseException] = [error]
    while pending:
        current = pending.pop()
        if isinstance(current, (KeyboardInterrupt, SystemExit)):
            return True
        if isinstance(current, BaseExceptionGroup):
            pending.extend(current.exceptions)
    return False


def _agent_error_boundary(method: Callable[_P, _R]) -> Callable[_P, _R]:
    """Recreate sanitized agent errors after clearing sensitive inner frames."""

    @wraps(method)
    def boundary(*args: _P.args, **kwargs: _P.kwargs) -> _R:
        replacement: BaseException | None = None
        try:
            return method(*args, **kwargs)
        except BaseException as error:
            if isinstance(error, _AgentCallbackSignal):
                callback_kind = error.callback_kind
                _scrub_exception(error)
                replacement = AgentCallbackError(callback_kind)
            elif isinstance(error, _SanitizedAgentError):
                replacement = error._sanitized_copy()
                _scrub_exception(error)
            else:
                raise

        # Raising after the except block prevents Python from retaining the caught
        # error in ``replacement.__context__``.  Clear call arguments so this public
        # traceback frame contains no controller or wire payload supplied to method.
        args = cast(Any, ())
        kwargs = cast(Any, {})
        if replacement is not None:
            raise replacement from None
        raise AssertionError("unreachable agent error boundary state")

    return boundary


def _policy_environment_error_boundary(
    operation: str,
) -> Callable[[Callable[_P, _R]], Callable[_P, _R]]:
    """Close errors escaping one public ``AgentEnvironment`` operation.

    Controller and wire implementations are allowed to retain rich errors for
    diagnostics.  This boundary deliberately does not: arbitrary transport,
    remote, bridge, validator, and exception-group failures are replaced with a
    closed operation code.  Errors already implementing ``_SanitizedAgentError``
    are recreated so their closed semantic contract survives without retaining the
    original exception graph.
    """

    if operation not in POLICY_ENVIRONMENT_OPERATIONS:
        raise ValueError("unsupported policy environment operation")

    def decorate(method: Callable[_P, _R]) -> Callable[_P, _R]:
        @wraps(method)
        def boundary(*args: _P.args, **kwargs: _P.kwargs) -> _R:
            replacement: BaseException | None = None
            try:
                return method(*args, **kwargs)
            except _AgentCallbackSignal as error:
                callback_kind = error.callback_kind
                _scrub_exception(error)
                replacement = AgentCallbackError(callback_kind)
            except (KeyboardInterrupt, SystemExit):
                args = cast(Any, ())
                kwargs = cast(Any, {})
                raise
            except Exception as error:
                if isinstance(error, _SanitizedAgentError):
                    replacement = error._sanitized_copy()
                else:
                    replacement = PolicyEnvironmentError(operation)
                _scrub_exception(error)
            except BaseException:
                # Preserve non-Exception control-flow signals, including a
                # BaseExceptionGroup containing KeyboardInterrupt/SystemExit.
                args = cast(Any, ())
                kwargs = cast(Any, {})
                raise

            # The replacement is raised only after the handler has deleted its
            # ``error`` local.  Rebind the variadic arguments so this sole public
            # wrapper frame does not retain ``self`` or caller-provided raw data.
            args = cast(Any, ())
            kwargs = cast(Any, {})
            if replacement is not None:
                raise replacement from None
            raise AssertionError("unreachable policy environment boundary state")

        return boundary

    return decorate


__all__ = [
    "AGENT_CALLBACK_ERROR_SCHEMA",
    "AGENT_CALLBACK_KINDS",
    "POLICY_ENVIRONMENT_ERROR_SCHEMA",
    "POLICY_ENVIRONMENT_OPERATIONS",
    "AgentCallbackError",
    "PolicyEnvironmentError",
]
