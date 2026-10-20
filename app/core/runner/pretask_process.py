"""Await one owned child; cancellation and stop finish its cleanup before return."""

import asyncio


async def run_pretask_process(command, *, cwd, env, is_stopping, log):
    if is_stopping():
        return False
    process = await asyncio.create_subprocess_exec(
        *command, cwd=str(cwd), env=env,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
    )
    output = asyncio.create_task(process.communicate())
    try:
        while not output.done():
            if is_stopping():
                return False
            await asyncio.wait({output}, timeout=0.1)
        stdout, stderr = await output
        if is_stopping():
            return False
        for level, data in (("INFO", stdout), ("WARNING", stderr)):
            for line in data.decode("utf-8", errors="replace").splitlines():
                if line.strip():
                    log(level, line)
        return process.returncode == 0
    finally:
        if process.returncode is None:
            try:
                process.kill()
            except ProcessLookupError:
                pass
            await process.wait()
        # communicate drains both pipes even during stop; no detached reader remains.
        if not output.done():
            await output
