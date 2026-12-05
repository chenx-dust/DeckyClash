import asyncio
import json
import logging
import os
from pathlib import Path
import shutil
from typing import Any, Dict, List, Optional, Tuple
import urllib.error
import urllib.request

import config
from core import CoreController
import dashboard
import decky
from decky import logger

from external import ExternalServer
import logs
import subscription
import upgrade
import webdav_backup
from metadata import PACKAGE_NAME
from settings import SettingsManager
import utils


class Plugin:
    _RELOAD_CONFIG_KEYS = {"override_dns", "enhanced_mode", "skip_steam_download"}
    _RESTART_CONFIG_KEYS = {"allow_remote_access"}
    _CORE_APPLY_DEBOUNCE_SECONDS = 1.0

    def __init__(self):
        self._core_generation: int = 0
        self._core_enabled: bool = False
        self._pending_apply_task: Optional[asyncio.Task] = None
        self._pending_apply_action: Optional[str] = None

    # Asyncio-compatible long-running code, executed in a task when the plugin is loaded
    async def _main(self):
        self._load_settings()
        logger.info(f"starting {PACKAGE_NAME} ...")
        try:
            upgrade.initialize_plugin()
        except Exception as e:
            logger.error(f"initialize_plugin: failed with {e}")
            logger.debug(f"stack trace: {utils.get_traceback(e)}")

        self._apply_log_level()
        logger.debug(f"os: {os.uname()}")
        logger.debug(f"environments: {os.environ}")
        logger.debug(f"settings: {self.settings.settings}")

        utils.init_ssl_context(self._get("disable_verify"))

        async def _on_core_exit(code: Optional[int]) -> None:
            self._invalidate_core_session()
            await decky.emit("core_exit", code)

        self.core = CoreController()
        self.core.set_exit_callback(_on_core_exit)
        if self._get("autostart"):
            await self.set_core_status(True)

        self.external = ExternalServer()
        from aiohttp import web
        async def _download_callback(request: web.Request) -> web.Response:
            import http
            try:
                link = request.query.get("link")
                if link is None:
                    raise ValueError("missing link query")
                success, error = await self.download_subscription(link)
                if not success:
                    raise RuntimeError(error)
                return web.Response(status=http.HTTPStatus.OK)
            except ValueError as e:
                logger.error(f"external_callback: value error {e}")
                return web.json_response({"error": str(e)}, status=http.HTTPStatus.BAD_REQUEST)
            except RuntimeError as e:
                logger.error(f"external_callback: runtime error {e}")
                return web.json_response({"error": str(e)}, status=http.HTTPStatus.INTERNAL_SERVER_ERROR)
        self.external.register_callback("/download_sub", _download_callback)
        async def _upload_callback(request: web.Request) -> web.Response:
            import http
            try:
                post_data = await request.post()
                file_field = post_data.get("file")
                if file_field is None or not hasattr(file_field, "filename"):
                    raise ValueError("missing file")
                file_name = file_field.filename or ""
                file_bytes = file_field.file.read()
                if not file_bytes:
                    raise ValueError("empty file")
                success, error = await self.import_subscription_file(file_name, file_bytes)
                if not success:
                    raise RuntimeError(error)
                return web.Response(status=http.HTTPStatus.OK)
            except ValueError as e:
                logger.error(f"external_upload_callback: value error {e}")
                return web.json_response({"error": str(e)}, status=http.HTTPStatus.BAD_REQUEST)
            except RuntimeError as e:
                logger.error(f"external_upload_callback: runtime error {e}")
                return web.json_response({"error": str(e)}, status=http.HTTPStatus.INTERNAL_SERVER_ERROR)
        self.external.register_callback("/upload_sub", _upload_callback)
        async def _list_logs_callback(request: web.Request) -> web.Response:
            import http
            if request.method != "GET":
                return web.json_response({"error": "method not allowed"}, status=http.HTTPStatus.METHOD_NOT_ALLOWED)
            try:
                log_files = await asyncio.to_thread(logs.list_logs)
                return web.json_response(
                    {"logs": log_files},
                    status=http.HTTPStatus.OK,
                    headers={"Cache-Control": "no-store"},
                )
            except Exception as e:
                logger.error(f"external_list_logs_callback: error {e}")
                logger.debug(f"stack trace: {utils.get_traceback(e)}")
                return web.json_response({"error": str(e)}, status=http.HTTPStatus.INTERNAL_SERVER_ERROR)
        self.external.register_callback("/list_logs", _list_logs_callback)
        async def _view_log_callback(request: web.Request) -> web.Response:
            import http
            if request.method != "GET":
                return web.json_response({"error": "method not allowed"}, status=http.HTTPStatus.METHOD_NOT_ALLOWED)
            try:
                name = request.query.get("name")
                if not name:
                    raise ValueError("missing log name")
                data = await asyncio.to_thread(logs.read_log_content, name)
                return web.json_response(
                    data,
                    status=http.HTTPStatus.OK,
                    headers={"Cache-Control": "no-store"},
                )
            except ValueError as e:
                logger.error(f"external_view_log_callback: value error {e}")
                return web.json_response({"error": str(e)}, status=http.HTTPStatus.BAD_REQUEST)
            except FileNotFoundError as e:
                logger.error(f"external_view_log_callback: not found {e}")
                return web.json_response({"error": str(e)}, status=http.HTTPStatus.NOT_FOUND)
            except Exception as e:
                logger.error(f"external_view_log_callback: error {e}")
                logger.debug(f"stack trace: {utils.get_traceback(e)}")
                return web.json_response({"error": str(e)}, status=http.HTTPStatus.INTERNAL_SERVER_ERROR)
        self.external.register_callback("/view_log", _view_log_callback)
        async def _download_log_callback(request: web.Request) -> web.StreamResponse:
            import http
            if request.method not in ("GET", "HEAD"):
                return web.json_response({"error": "method not allowed"}, status=http.HTTPStatus.METHOD_NOT_ALLOWED)
            try:
                name = request.query.get("name")
                if not name:
                    raise ValueError("missing log name")
                file_path = await asyncio.to_thread(logs.resolve_log_path, name)
                return web.FileResponse(
                    path=file_path,
                    headers={
                        "Content-Disposition": logs.build_content_disposition(file_path.name),
                        "Cache-Control": "no-store",
                    },
                )
            except ValueError as e:
                logger.error(f"external_download_log_callback: value error {e}")
                return web.json_response({"error": str(e)}, status=http.HTTPStatus.BAD_REQUEST)
            except FileNotFoundError as e:
                logger.error(f"external_download_log_callback: not found {e}")
                return web.json_response({"error": str(e)}, status=http.HTTPStatus.NOT_FOUND)
            except Exception as e:
                logger.error(f"external_download_log_callback: error {e}")
                logger.debug(f"stack trace: {utils.get_traceback(e)}")
                return web.json_response({"error": str(e)}, status=http.HTTPStatus.INTERNAL_SERVER_ERROR)
        self.external.register_callback("/download_log", _download_log_callback)
        if self._get("external_run_bg"):
            await self.set_external_status(True)

        if self._get("auto_check_update"):
            await self.check_update()

    # Function called first during the unload process, utilize this to handle your plugin being removed
    async def _unload(self):
        self._invalidate_core_session()
        if getattr(self, "core", None) is not None and self.core.is_running:
            await self.core.stop()

    def generate_config(self):
        return config.generate_config(
            subscription.get_path(self._get("current")),
            CoreController.CONFIG_PATH,
            self._get("secret"),
            self._get("override_dns"),
            config.EnhancedMode(self._get("enhanced_mode")),
            self._get("controller_port"),
            self._get("allow_remote_access"),
            str(dashboard.DASHBOARD_DIR),
            self._get("dashboard", True),
            self._get("skip_steam_download"),
            logs.LogLevel.parse(self._get("log_level", True)) or logs.LogLevel.INFO,
        )

    async def get_core_status(self) -> bool:
        is_running = self.core.is_running
        logger.debug(f"get_core_status: {is_running}")
        return is_running

    def _cancel_pending_apply(self) -> None:
        task = self._pending_apply_task
        self._pending_apply_task = None
        self._pending_apply_action = None
        if task is not None and task is not asyncio.current_task() and not task.done():
            task.cancel()

    def _invalidate_core_session(self) -> None:
        self._cancel_pending_apply()
        self._core_enabled = False
        self._core_generation += 1

    def _is_core_generation_active(self, gen: int) -> bool:
        return (
            getattr(self, "core", None) is not None
            and self._core_enabled
            and self._core_generation == gen
        )

    def _schedule_core_apply(self, action: str) -> None:
        if getattr(self, "core", None) is None or not self._core_enabled or not self.core.is_running:
            return
        # "restart" takes precedence over "reload" when both occur in the debounce window
        next_action = "restart" if (self._pending_apply_action == "restart" or action == "restart") else "reload"
        self._cancel_pending_apply()
        self._pending_apply_action = next_action
        gen = self._core_generation

        async def _debounced() -> None:
            try:
                await asyncio.sleep(self._CORE_APPLY_DEBOUNCE_SECONDS)
            except asyncio.CancelledError:
                return
            if self._pending_apply_task is asyncio.current_task():
                self._pending_apply_task = None
                self._pending_apply_action = None
            if not self._is_core_generation_active(gen) or not self.core.is_running:
                return
            try:
                if next_action == "restart":
                    await self.restart_core()
                else:
                    await self.reload_core()
            except Exception as e:
                logger.error(f"_schedule_core_apply ({next_action}): failed with {e}")
                logger.debug(f"stack trace: {utils.get_traceback(e)}")

        self._pending_apply_task = asyncio.create_task(_debounced())

    async def set_core_status(self, status: bool) -> Tuple[bool, Optional[str]]:
        gen: Optional[int] = None
        try:
            if status:
                self._cancel_pending_apply()
                self._core_generation += 1
                self._core_enabled = True
                gen = self._core_generation
                await self.generate_config()
                if not self._is_core_generation_active(gen):
                    return True, None
                await self.core.start()
            else:
                self._invalidate_core_session()
                await self.core.stop()
        except Exception as e:
            if status and gen is not None and self._core_generation == gen:
                self._core_enabled = False
            logger.error(f"set_core_status: failed with {e}")
            logger.debug(f"stack trace: {utils.get_traceback(e)}")
            return False, str(e)
        return True, None

    async def _controller_request(self, method: str, path: str, payload: Dict[str, Any]) -> int:
        port = self._get("controller_port")
        secret = self._get("secret")
        timeout = self._get("timeout")
        data = json.dumps(payload).encode("utf-8")
        headers = {
            "Content-Type": "application/json",
            "Authorization": f"Bearer {secret}",
        }

        def _send() -> int:
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            req = urllib.request.Request(
                f"http://127.0.0.1:{port}{path}",
                data=data,
                headers=headers,
                method=method,
            )
            try:
                with opener.open(req, timeout=timeout) as resp:
                    return resp.status
            except urllib.error.HTTPError as e:
                return e.code

        return await asyncio.to_thread(_send)

    async def _patch_core_config(self, payload: Dict[str, Any]) -> bool:
        if getattr(self, "core", None) is None or not self.core.is_running:
            return True
        try:
            status = await self._controller_request("PATCH", "/configs", payload)
            if not (200 <= status < 300):
                logger.error(f"_patch_core_config: failed with status code {status}")
                return False
        except Exception as e:
            logger.error(f"_patch_core_config: failed with {e}")
            logger.debug(f"stack trace: {utils.get_traceback(e)}")
            return False
        return True

    async def _fallback_hard_restart(self, gen: int) -> None:
        if not self._is_core_generation_active(gen):
            logger.info("fallback restart aborted: core session invalidated")
            return
        logger.info("restarting core ...")
        await self.core.stop()
        if not self._is_core_generation_active(gen):
            logger.info("fallback restart aborted after stop: core session invalidated")
            return
        await self.core.start()

    async def _restart_core_for_generation(self, gen: int) -> None:
        if not self._is_core_generation_active(gen) or not self.core.is_running:
            logger.warning("restart_core: core is not running")
            return
        logger.debug("soft restarting core ...")
        await self.generate_config()
        if not self._is_core_generation_active(gen):
            logger.info("restart_core aborted after generate_config: core session invalidated")
            return
        try:
            status = await self._controller_request("POST", "/restart", {"payload": ""})
            if not self._is_core_generation_active(gen):
                logger.info("restart_core aborted after request: core session invalidated")
                return
            if not (200 <= status < 300):
                logger.error(f"restart_core: failed with status code {status}")
                await self._fallback_hard_restart(gen)
        except Exception as e:
            logger.error(f"restart_core: failed with {e}")
            logger.debug(f"stack trace: {utils.get_traceback(e)}")
            if not self._is_core_generation_active(gen):
                logger.info("restart_core aborted after error: core session invalidated")
                return
            await self._fallback_hard_restart(gen)

    async def reload_core(self) -> None:
        if getattr(self, "core", None) is None or not self._core_enabled or not self.core.is_running:
            logger.warning("reload_core: core is not running")
            return
        if self._pending_apply_action == "restart":
            await self.restart_core()
            return
        self._cancel_pending_apply()
        gen = self._core_generation
        logger.debug("reloading core config ...")
        await self.generate_config()
        if not self._is_core_generation_active(gen):
            logger.info("reload_core aborted after generate_config: core session invalidated")
            return
        try:
            status = await self._controller_request(
                "PUT",
                "/configs?force=true",
                {"path": CoreController.CONFIG_PATH, "payload": ""},
            )
            if not self._is_core_generation_active(gen):
                logger.info("reload_core aborted after request: core session invalidated")
                return
            if not (200 <= status < 300):
                logger.error(f"reload_core: failed with status code {status}")
                await self._restart_core_for_generation(gen)
        except Exception as e:
            logger.error(f"reload_core: failed with {e}")
            logger.debug(f"stack trace: {utils.get_traceback(e)}")
            if not self._is_core_generation_active(gen):
                logger.info("reload_core aborted after error: core session invalidated")
                return
            await self._restart_core_for_generation(gen)

    async def restart_core(self) -> None:
        if getattr(self, "core", None) is None or not self._core_enabled or not self.core.is_running:
            logger.warning("restart_core: core is not running")
            return
        self._cancel_pending_apply()
        gen = self._core_generation
        await self._restart_core_for_generation(gen)

    async def kill_core(self) -> bool:
        self._invalidate_core_session()
        return CoreController.kill(self._get("timeout"))

    async def get_config(self) -> dict:
        config = {
            "status": self.core.is_running,
            "current": self._get("current", True),
            "secret": self._get("secret"),
            "override_dns": self._get("override_dns"),
            "enhanced_mode": self._get("enhanced_mode"),
            "allow_remote_access": self._get("allow_remote_access"),
            "autostart": self._get("autostart"),
            "dashboard": self._get("dashboard", True),
            "controller_port": self._get("controller_port"),
            "skip_steam_download": self._get("skip_steam_download"),
            "log_level": await self.get_log_level(),
        }
        logger.debug(config)
        return config

    async def get_config_value(self, key: str):
        value = self.settings.getSetting(key)
        logger.debug(f"get_config_value: {key} => {value}")
        return value

    async def set_config_value(self, key: str, value: Any):
        PERMITTED_KEYS = [
            "override_dns",
            "enhanced_mode",
            "allow_remote_access",
            "autostart",
            "dashboard",
            "external_run_bg",
            "auto_check_update",
            "auto_update_subscription",
            "skip_steam_download",
        ]
        if key not in PERMITTED_KEYS:
            logger.error(f"set_config_value: not permitted key {key}")
            return
        prev = self.settings.getSetting(key)
        self.settings.setSetting(key, value)
        logger.debug(f"set_config_value: {key} => {value}")
        if (
            prev != value
            and getattr(self, "core", None) is not None
            and self._core_enabled
            and self.core.is_running
        ):
            if key in self._RESTART_CONFIG_KEYS:
                self._schedule_core_apply("restart")
            elif key in self._RELOAD_CONFIG_KEYS:
                self._schedule_core_apply("reload")

    async def get_webdav_config(self) -> dict:
        config = {
            "url": self._get("webdav_url", True) or "",
            "username": self._get("webdav_username", True) or "",
            "password": self._get("webdav_password", True) or "",
        }
        logger.debug("get_webdav_config")
        return config

    async def set_webdav_config(self, url: str, username: str, password: str) -> Tuple[bool, str]:
        try:
            self.settings.setSetting("webdav_url", url.strip())
            self.settings.setSetting("webdav_username", username.strip())
            self.settings.setSetting("webdav_password", password)
            logger.info("set_webdav_config: updated")
            return True, ""
        except Exception as e:
            logger.error(f"set_webdav_config: failed with {e}")
            logger.debug(f"stack trace: {utils.get_traceback(e)}")
            return False, str(e)

    async def backup_settings_to_webdav(self) -> Tuple[bool, str]:
        try:
            await webdav_backup.backup_settings(
                decky.DECKY_PLUGIN_SETTINGS_DIR,
                self._get("webdav_url"),
                self._get("webdav_username", True) or "",
                self._get("webdav_password", True) or "",
                self._get("timeout"),
            )
            return True, ""
        except Exception as e:
            logger.error(f"backup_settings_to_webdav: failed with {e}")
            logger.debug(f"stack trace: {utils.get_traceback(e)}")
            return False, str(e)

    async def test_webdav_config(self) -> Tuple[bool, str]:
        try:
            await webdav_backup.test_connection(
                self._get("webdav_url"),
                self._get("webdav_username", True) or "",
                self._get("webdav_password", True) or "",
                self._get("timeout"),
            )
            return True, ""
        except Exception as e:
            logger.error(f"test_webdav_config: failed with {e}")
            logger.debug(f"stack trace: {utils.get_traceback(e)}")
            return False, str(e)

    async def restore_settings_from_webdav(self) -> Tuple[bool, str]:
        try:
            self._invalidate_core_session()
            if self.core.is_running:
                await self.core.stop()
            await webdav_backup.restore_settings(
                decky.DECKY_PLUGIN_SETTINGS_DIR,
                self._get("webdav_url"),
                self._get("webdav_username", True) or "",
                self._get("webdav_password", True) or "",
                self._get("timeout"),
            )
            self._load_settings()
            self._apply_log_level()
            return True, ""
        except Exception as e:
            logger.error(f"restore_settings_from_webdav: failed with {e}")
            logger.debug(f"stack trace: {utils.get_traceback(e)}")
            return False, str(e)

    async def upgrade(self, res: str, version: str) -> Tuple[bool, Optional[str]]:
        if res not in upgrade.RESOURCE_TYPE_VALUES:
            logger.error(f"upgrade: invalid resource {res}")
            return False, "invalid resource"
        res_type = upgrade.ResourceType(res)
        try:
            await upgrade.upgrade(res_type, version)
        except Exception as e:
            logger.error(f"upgrade: failed with {e}")
            logger.debug(f"stack trace: {utils.get_traceback(e)}")
            return False, str(e)
        return True, None

    async def cancel_upgrade(self, res: str) -> None:
        if res not in upgrade.RESOURCE_TYPE_VALUES:
            logger.error(f"cancel_upgrade: invalid resource {res}")
            return
        res_type = upgrade.ResourceType(res)
        upgrade.cancel_upgrade(res_type)

    async def get_version(self, res: str) -> str:
        if res not in upgrade.RESOURCE_TYPE_VALUES:
            logger.error(f"get_version: invalid resource {res}")
            return ""
        res_type = upgrade.ResourceType(res)
        try:
            match res_type:
                case upgrade.ResourceType.PLUGIN:
                    version = decky.DECKY_PLUGIN_VERSION
                    if version[0].isdigit():
                        version = "v" + version
                case upgrade.ResourceType.CORE:
                    version = CoreController.get_version()
        except Exception as e:
            logger.error(f"get_version: {res} failed with {type(e)} {e}")
            logger.debug(f"stack trace: {utils.get_traceback(e)}")
            return ""
        logger.debug(f"get_version: {res} {version}")
        return version

    async def get_architecture(self) -> str:
        return upgrade.get_mihomo_arch()

    async def get_latest_version(self, res: str, channel: str = "") -> str:
        if res not in upgrade.RESOURCE_TYPE_VALUES:
            logger.error(f"get_latest_version: invalid resource {res}")
            return ""
        res_type = upgrade.ResourceType(res)
        try:
            version = await upgrade.get_latest_version(res_type, self._get("timeout"), self._get("debounce_time"), channel)
        except Exception as e:
            logger.error(f"get_latest_version: failed with {e}")
            logger.debug(f"stack trace: {utils.get_traceback(e)}")
            return ""
        logger.debug(f"get_latest_version: {res} {version}")
        return version

    async def is_upgrading(self, res: str) -> bool:
        if res not in upgrade.RESOURCE_TYPE_VALUES:
            logger.error(f"is_upgrading: invalid resource {res}")
            return False
        res_type = upgrade.ResourceType(res)
        rtn = upgrade.is_upgrading(res_type)
        logger.debug(f"is_upgrading: {res} {rtn}")
        return rtn

    async def get_dashboard_list(self) -> List[str]:
        dashboard_list = dashboard.get_dashboard_list()
        logger.debug(f"get_dashboard_list: {dashboard_list}")
        return dashboard_list

    async def get_subscription_list(self) -> Dict[str, str]:
        subs: subscription.SubscriptionDict = self.settings.getSetting("subscriptions")
        logger.debug(f"get_subscription_list: {subs}")
        return subs

    async def update_subscription(self, name: str) -> Tuple[bool, Optional[str]]:
        logger.info(f"update_subscription: updating {name}")
        subs: subscription.SubscriptionDict = self.settings.getSetting("subscriptions")
        if name not in subs:
            logger.error(f"update_subscription: {name} not found")
            return False, "subscription not found"
        if subs[name].startswith("local://"):
            logger.error(f"update_subscription: {name} is local subscription")
            return False, "local subscription"
        result = await subscription.update_sub(
            name,
            subs[name],
            self._get("timeout"),
            self._get("user_agent_override"),
        )
        if result is None:
            if self.core.is_running and name == self._get("current"):
                await self.reload_core()
            return True, None
        else:
            return False, result

    async def update_all_subscriptions(self) -> None:
        subs: subscription.SubscriptionDict = self.settings.getSetting("subscriptions")
        current = self._get("current", True)
        remote_subs = [(name, url) for name, url in subs.items() if not url.startswith("local://")]
        if len(remote_subs) == 0:
            return

        results = await asyncio.gather(*[
            subscription.update_sub(
                name,
                url,
                self._get("timeout"),
                self._get("user_agent_override"),
            )
            for name, url in remote_subs
        ])

        current_updated = False
        for (name, _), error in zip(remote_subs, results):
            if error is not None:
                logger.error(f"update_all_subscriptions: failed to update {name}: {error}")
                continue
            if name == current:
                current_updated = True

        if self.core.is_running and current_updated:
            await self.reload_core()

    async def duplicate_subscription(self, name: str) -> None:
        subs: subscription.SubscriptionDict = self.settings.getSetting("subscriptions")
        new_name = subscription.duplicate_sub(subs, name)
        if new_name is not None:
            logger.info(f"duplicated subscription: {name} to {new_name}")
            subs[new_name] = subs[name]
            self.settings.setSetting("subscriptions", subs)

    async def edit_subscription(self, name: str, new_name: str, new_url: str) -> None:
        subs: subscription.SubscriptionDict = self.settings.getSetting("subscriptions")
        new_name = utils.sanitize_filename(new_name)
        logger.info(f"edit_subscription: {name} => {new_name}, {utils.redact_url(new_url)}")
        if name in subs:
            if new_name == name:
                subs[name] = new_url
            elif new_name in subs:
                logger.error(f"edit_subscription: duplicated name {new_name}")
                return
            else:
                try:
                    new_path = subscription.get_path(new_name)
                    if os.path.exists(new_path):
                        os.remove(new_path)
                    shutil.move(subscription.get_path(name), new_path)
                except Exception as e:
                    logger.error(f"edit_subscription: move error {e}")
                    logger.debug(f"stack trace: {utils.get_traceback(e)}")
                    return
                subs.pop(name)
                subs[new_name] = new_url
            self.settings.setSetting("subscriptions", subs)
        else:
            logger.error(f"edit_subscription: {name} not found")

    async def download_subscription(self, url: str) -> Tuple[bool, Optional[str]]:
        subs: subscription.SubscriptionDict = self.settings.getSetting("subscriptions")
        ok, data = subscription.download_sub(
            url,
            subs,
            self._get("timeout"),
            self._get("user_agent_override"),
        )
        if ok:
            name, url = data
            subs[name] = url
            self.settings.setSetting("subscriptions", subs)
            if self.settings.getSetting("current") is None:
                self.settings.setSetting("current", name)
            await decky.emit("sub_update", name)
            return True, None
        else:
            return False, data # type: ignore

    async def import_subscription_file(self, file_name: str, file_bytes: bytes) -> Tuple[bool, Optional[str]]:
        subs: subscription.SubscriptionDict = self.settings.getSetting("subscriptions")
        ok, data = subscription.import_sub(file_name, file_bytes, subs)
        if ok:
            name, url = data
            subs[name] = url
            self.settings.setSetting("subscriptions", subs)
            if self.settings.getSetting("current") is None:
                self.settings.setSetting("current", name)
            await decky.emit("sub_update", name)
            return True, None
        else:
            return False, data # type: ignore

    async def remove_subscription(self, name: str) -> None:
        logger.info(f"removing subscription: {name}")
        subs: subscription.SubscriptionDict = self.settings.getSetting("subscriptions")
        if name in subs:
            subs.pop(name)
            try:
                os.remove(subscription.get_path(name))
            except Exception as e:
                logger.error(f"remove_subscription: {e}")
                logger.debug(f"stack trace: {utils.get_traceback(e)}")
            if self.settings.getSetting("current") == name:
                self.settings.setSetting("current", None)
            self.settings.setSetting("subscriptions", subs)

    async def set_current(self, name: str) -> bool:
        logger.debug(f"setting current to: {name}")
        if name in self.settings.getSetting("subscriptions"):
            self.settings.setSetting("current", name)
            return True
        else:
            return False

    async def reorder_subscriptions(self, names: List[str]) -> None:
        subs: subscription.SubscriptionDict = self.settings.getSetting("subscriptions")
        logger.debug(f"reorder_subscriptions: current: {subs.keys()} target: {names}")
        if set(names) != set(subs.keys()):
            logger.error(f"reorder_subscriptions: unmatched target")
            return
        self.settings.setSetting("subscriptions", {k: subs[k] for k in names})

    async def get_ip(self) -> str:
        return await asyncio.to_thread(utils.get_ip)

    async def install_geos(self) -> Tuple[bool, str]:
        try:
            await upgrade.download_geos()
        except Exception as e:
            logger.debug(f"stack trace: {utils.get_traceback(e)}")
            return False, str(e)
        return True, ""

    async def install_dashboards(self) -> Tuple[bool, str]:
        try:
            await upgrade.download_dashboards()
        except Exception as e:
            logger.debug(f"stack trace: {utils.get_traceback(e)}")
            return False, str(e)
        return True, ""

    async def set_external_status(self, status: bool) -> None:
        if status:
            await self.external.run(self._get("external_port"))
        else:
            await self.external.stop()

    async def check_update(self) -> None:
        name_map = {
            upgrade.ResourceType.PLUGIN: "DeckyClash",
            upgrade.ResourceType.CORE: "Mihomo",
        }
        for res in upgrade.RESOURCE_TYPE_ENUMS:
            current = await self.get_version(res.value)
            channel = ""
            if res == upgrade.ResourceType.PLUGIN and current.startswith("nightly-"):
                channel = "nightly"
            elif res == upgrade.ResourceType.CORE and current.startswith("alpha-"):
                channel = "alpha"

            latest = await self.get_latest_version(res.value, channel)
            if current and latest and current != latest:
                logger.info(f"check_update: {res} {channel or 'latest'} {current} => {latest}")
                await decky.emit("upgrade_notice", f"{name_map[res]}: {current} => {latest}")

    async def get_log_level(self) -> str:
        return (logs.LogLevel.parse(self._get("log_level", True)) or logs.LogLevel.INFO).value

    async def set_log_level(self, level: str) -> Tuple[bool, str]:
        parsed = logs.LogLevel.parse(level)
        if parsed is None:
            logger.error(f"set_log_level: invalid level {level}")
            return False, f"Invalid log level: {level}"
        self.settings.setSetting("log_level", parsed.value)
        logger.setLevel(parsed.python_level)
        logger.info(f"log level set to {parsed.value}")
        if getattr(self, "core", None) is not None and self._core_enabled and self.core.is_running:
            gen = self._core_generation
            synced = await self._patch_core_config({"log-level": parsed.mihomo_level})
            if synced:
                logger.info(f"mihomo log level synced to {parsed.mihomo_level}")
            elif self._is_core_generation_active(gen):
                logger.warning("set_log_level: falling back to reload_core")
                try:
                    await self.reload_core()
                except Exception as e:
                    logger.error(f"set_log_level: failed to reload core: {e}")
                    logger.debug(f"stack trace: {utils.get_traceback(e)}")
        return True, ""

    async def get_log_files(self) -> List[Dict[str, Any]]:
        try:
            return await asyncio.to_thread(
                logs.list_logs,
                decky.DECKY_PLUGIN_LOG_DIR,
                getattr(decky, "DECKY_PLUGIN_LOG", None),
            )
        except Exception as e:
            logger.error(f"get_log_files: failed with {e}")
            return []

    async def get_log_content(
        self,
        filename: str,
        max_lines: int = logs.DEFAULT_MAX_LINES,
    ) -> Tuple[bool, Optional[Dict[str, Any]], str]:
        for target_logger in (logger, logging.getLogger()):
            for handler in getattr(target_logger, "handlers", ()):
                try:
                    handler.flush()
                except Exception:
                    pass
        try:
            data = await asyncio.to_thread(
                logs.read_log_content,
                filename,
                max_lines,
                logs.DEFAULT_MAX_BYTES,
                decky.DECKY_PLUGIN_LOG_DIR,
            )
            return True, data, ""
        except Exception as e:
            logger.error(f"get_log_content: failed with {e}")
            return False, None, str(e)

    def _apply_log_level(self) -> logs.LogLevel:
        raw_level = self._get("log_level", True)
        level = logs.LogLevel.parse(raw_level) or logs.LogLevel.INFO
        if raw_level != level.value:
            self.settings.setSetting("log_level", level.value)
        logger.setLevel(level.python_level)
        logger.info(f"log level set to {level.value}")
        return level

    def _get(self, key: str, allow_none: bool = False) -> Any:
        if allow_none:
            return self.settings.getSetting(key)
        else:
            value = self.settings.getSetting(key)
            if value is None:
                raise ValueError(f'Value of "{key}" is None')
            return value

    def _load_settings(self) -> None:
        self.settings = SettingsManager(
            name="config", settings_directory=decky.DECKY_PLUGIN_SETTINGS_DIR
        )
        self._initialize_settings_defaults()

    def _set_default(self, key: str, value: Any) -> None:
        if self.settings.getSetting(key) is None:
            self.settings.setSetting(key, value)

    def _initialize_settings_defaults(self) -> None:
        self._set_default("subscriptions", {})
        self._set_default("secret", utils.rand_thing())
        self._set_default("override_dns", True)
        self._set_default("enhanced_mode", config.EnhancedMode.FakeIP.value)
        self._set_default("controller_port", 9090)
        self._set_default("external_port", 50581)
        self._set_default("allow_remote_access", False)
        self._set_default("autostart", False)
        self._set_default("timeout", 15.0)
        self._set_default("user_agent_override", "")
        self._set_default("debounce_time", 10.0)
        self._set_default("disable_verify", False)
        self._set_default("external_run_bg", False)
        self._set_default("auto_check_update", True)
        self._set_default("auto_update_subscription", False)
        self._set_default("skip_steam_download", False)
        self._set_default("log_level", logs.LogLevel.INFO.value)
        self._set_default("webdav_url", "")
        self._set_default("webdav_username", "")
        self._set_default("webdav_password", "")
