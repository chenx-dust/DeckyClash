import asyncio
import os
from pathlib import Path
import subprocess
from typing import Awaitable, Callable, Optional, List

import decky
from decky import logger
import utils

LAST_CORE_VERSION = "1.19.25"

ExitCallback = Callable[[Optional[int]], Awaitable[None]]

class CoreController:
    BIN_NAME = "mihomo"
    CORE_PATH = os.path.join(decky.DECKY_PLUGIN_DIR, "bin", BIN_NAME)
    CONFIG_PATH = os.path.join(decky.DECKY_PLUGIN_RUNTIME_DIR, "running_config.yaml")
    RESOURCE_DIR = decky.DECKY_PLUGIN_RUNTIME_DIR
    STOP_TIMEOUT = 5.0

    def __init__(self):

        self._process: Optional[asyncio.subprocess.Process] = None
        self._command: List[str] = []
        self._exit_callback: Optional[ExitCallback] = None
        self._monitor_task: Optional[asyncio.Task] = None
        self._logfile = None
        self._lock = asyncio.Lock()

    @property
    def is_running(self) -> bool:
        if not self._process:
            return False
        if self._process.returncode is None:
            return True
        return False

    @classmethod
    def _gen_cmd(cls, config_path: str) -> List[str]:
        return [
            cls.CORE_PATH,
            "-f",
            config_path,
            "-d",
            cls.RESOURCE_DIR,
        ]

    async def start(self) -> None:
        async with self._lock:
            if self._process and self._process.returncode is None:
                logger.warning("core is already running")
                return

            command = self._gen_cmd(self.CONFIG_PATH)
            logger.info(f"starting core: {' '.join(command)}")
            self._command = command

            if self._logfile:
                try:
                    self._logfile.close()
                except Exception:
                    pass
                self._logfile = None

            log_path = os.path.join(decky.DECKY_PLUGIN_LOG_DIR, "core.log")
            logger.info(f"core log file: {log_path}")
            self._logfile = open(log_path, 'w')

            try:
                proc = await asyncio.create_subprocess_exec(
                    *command,
                    stdout=self._logfile,
                    stderr=self._logfile,
                    env=utils.env_fix(),
                )
                self._process = proc
                logger.debug(f"core pid: {proc.pid}")
                self._monitor_task = asyncio.create_task(self._monitor_exit(proc))
            except Exception as e:
                logger.error(f"failed to start core: {str(e)}")
                if self._logfile:
                    self._logfile.close()
                    self._logfile = None
                raise

    async def stop(self, timeout: float = STOP_TIMEOUT) -> None:
        async with self._lock:
            proc = self._process
            monitor_task = self._monitor_task
            self._monitor_task = None
            if monitor_task is not None and monitor_task is not asyncio.current_task():
                monitor_task.cancel()
                try:
                    await monitor_task
                except asyncio.CancelledError:
                    pass

            if proc is None:
                logger.warning("no running core")
                if self._logfile:
                    self._logfile.close()
                    self._logfile = None
                return

            if proc.returncode is None:
                logger.info(f"terminating core (PID: {proc.pid})")
                try:
                    proc.terminate()
                except ProcessLookupError:
                    pass
                except Exception as e:
                    logger.error(f"failed to terminate core with error: {e}")
                    try:
                        proc.kill()
                    except ProcessLookupError:
                        pass
                    except Exception:
                        self.kill(timeout)

                try:
                    await asyncio.wait_for(proc.wait(), timeout=timeout)
                except asyncio.TimeoutError:
                    logger.warning(f"core (PID: {proc.pid}) did not exit within {timeout}s, killing")
                    try:
                        proc.kill()
                    except ProcessLookupError:
                        pass
                    except Exception as e:
                        logger.error(f"failed to kill core with error: {e}")
                        self.kill(timeout)
                    try:
                        await asyncio.wait_for(proc.wait(), timeout=timeout)
                    except asyncio.TimeoutError as e:
                        logger.error(f"core (PID: {proc.pid}) did not exit after kill")
                        raise RuntimeError(f"core (PID: {proc.pid}) did not exit after kill") from e

            if self._process is proc:
                self._process = None
            logger.debug("core terminated")
            if self._logfile:
                self._logfile.close()
                self._logfile = None

    async def restart(self, timeout: float = STOP_TIMEOUT) -> None:
        logger.info("restarting core ...")
        await self.stop(timeout=timeout)
        await self.start()

    async def _monitor_exit(self, proc: asyncio.subprocess.Process):
        returncode = await proc.wait()
        logger.debug(f"core exited with code: {returncode}")

        if self._process is proc:
            self._process = None
            if self._logfile:
                self._logfile.close()
                self._logfile = None

        if self._exit_callback is not None:
            try:
                await self._exit_callback(returncode)
            except Exception as e:
                logger.error(f"error in exit callback: {str(e)}")

    def set_exit_callback(self, callback: Optional[ExitCallback]):
        self._exit_callback = callback

    @classmethod
    def check_config(cls, config_path: str) -> bool:
        command = cls._gen_cmd(config_path)
        command.append("-t")
        logger.debug(f"check_config: {' '.join(command)}")

        try:
            return_code = subprocess.call(command)
        except Exception as e:
            logger.error(f"failed to start core: {e}")
            raise

        logger.debug(f"check_config: return code: {return_code}")
        return return_code == 0

    @classmethod
    def get_version(cls) -> str:
        try:
            cmd = [ cls.CORE_PATH, "-v" ]
            logger.debug(f"get_version: cmd: {' '.join(cmd)}")
            output = subprocess.check_output(cmd)
        except Exception as e:
            logger.error(f"get_version: failed to start core: {str(e)}")
            return ""

        logger.debug(f"get_version: output: {output}")
        for s in output.decode().split(" "):
            if s.startswith("v") or s.startswith("alpha-"):
                global LAST_CORE_VERSION
                LAST_CORE_VERSION = s.strip()
                return LAST_CORE_VERSION
        return ""

    @classmethod
    def kill(cls, timeout: Optional[float] = None) -> bool:
        logger.debug(f"killing core by process name: {cls.BIN_NAME}")

        try:
            result = subprocess.run(
                ["pkill", "-KILL", "-x", cls.BIN_NAME],
                capture_output=True,
                text=True,
                timeout=timeout,
            )
        except Exception as e:
            logger.error(f"kill core: failed with {e}")
            return False

        if result.returncode == 0:
            return True

        logger.error(
            "kill core: pkill failed with code %s, stdout=%s, stderr=%s",
            result.returncode,
            result.stdout.strip(),
            result.stderr.strip(),
        )
        return False
