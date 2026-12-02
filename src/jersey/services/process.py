from __future__ import annotations

import asyncio
import json
import logging
import sys
from collections.abc import Mapping, Sequence
from typing import Any

log = logging.getLogger(__name__)


class ProcessExecutionError(RuntimeError):
    """A child process failed, timed out, or violated the JSON protocol."""


async def run_json_process(
    module: str,
    operation: str,
    payload: Mapping[str, Any],
    *,
    timeout_seconds: float = 120,
    env: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Run a module as a child process and validate its JSON response."""
    command: Sequence[str] = (sys.executable, "-m", module, operation)
    process = await asyncio.create_subprocess_exec(
        *command,
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        env=env,
    )
    input_bytes = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    try:
        async with asyncio.timeout(timeout_seconds):
            stdout, stderr = await process.communicate(input_bytes)
    except TimeoutError as exc:
        if process.returncode is None:
            process.kill()
            await process.wait()
        raise ProcessExecutionError(
            f"{module} {operation} timed out after {timeout_seconds:.0f}s"
        ) from exc
    except asyncio.CancelledError:
        if process.returncode is None:
            process.terminate()
            try:
                async with asyncio.timeout(3):
                    await process.wait()
            except TimeoutError:
                if process.returncode is None:
                    process.kill()
                    await process.wait()
        raise

    if stderr:
        log.info(
            "%s %s stderr: %s",
            module,
            operation,
            stderr.decode("utf-8", "replace")[-4000:].strip(),
        )
    log.debug("%s %s produced %d stdout bytes", module, operation, len(stdout))
    if process.returncode != 0:
        raise ProcessExecutionError(
            f"{module} {operation} exited with code {process.returncode}"
        )
    try:
        result = json.loads(stdout.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ProcessExecutionError(f"{module} {operation} returned invalid JSON") from exc
    if not isinstance(result, dict):
        raise ProcessExecutionError(
            f"{module} {operation} returned a non-object JSON response"
        )
    return result
