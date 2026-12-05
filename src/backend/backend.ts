import { callable } from "@decky/api";
import { Config, LogContent, LogFileInfo, LogLevel, ResourceType, WebDAVConfig } from ".";

export const getCoreStatus = callable<[], boolean>("get_core_status");
export const setCoreStatus = callable<[boolean], [boolean, string]>("set_core_status");
export const reloadCore = callable<[], []>("reload_core");
export const restartCore = callable<[], []>("restart_core");
export const killCore = callable<[], boolean>("kill_core");

export const getConfig = callable<[], Config>("get_config");
export const getConfigValue = callable<[string], any>("get_config_value");
export const setConfigValue = callable<[string, any], []>("set_config_value");
export const getWebDAVConfig = callable<[], WebDAVConfig>("get_webdav_config");
export const setWebDAVConfig = callable<[string, string, string], [boolean, string]>("set_webdav_config");
export const testWebDAVConfig = callable<[], [boolean, string]>("test_webdav_config");
export const backupSettingsToWebDAV = callable<[], [boolean, string]>("backup_settings_to_webdav");
export const restoreSettingsFromWebDAV = callable<[], [boolean, string]>("restore_settings_from_webdav");

export const checkUpdate = callable<[], []>("check_update");
export const upgrade = callable<[ResourceType, string?], [boolean, string]>("upgrade");
export const cancelUpgrade = callable<[ResourceType], []>("cancel_upgrade");
export const getVersion = callable<[ResourceType], string>("get_version");
export const getArchitecture = callable<[], string>("get_architecture");
export const getLatestVersion = callable<[ResourceType, string?], string>("get_latest_version");
export const isUpgrading = callable<[ResourceType], boolean>("is_upgrading");

export const installGeos = callable<[], [boolean, string]>("install_geos");
export const installDashboards = callable<[], [boolean, string]>("install_dashboards");

export const getSubscriptionList = callable<[], Record<string, string>>("get_subscription_list");
export const updateSubscription = callable<[string], [boolean, string]>("update_subscription");
export const updateAllSubscriptions = callable<[], []>("update_all_subscriptions");
export const downloadSubscription = callable<[string], [boolean, string]>("download_subscription");
export const removeSubscription = callable<[string], []>("remove_subscription");
export const duplicateSubscription = callable<[string], []>("duplicate_subscription");
export const editSubscription = callable<[string, string, string], []>("edit_subscription");
export const setCurrent = callable<[string], boolean>("set_current");
export const reorderSubscriptions = callable<[string[]], []>("reorder_subscriptions");

export const getDashboardList = callable<[], string[]>("get_dashboard_list");

export const getIP = callable<[], string>("get_ip");
export const setExternalStatus = callable<[boolean], []>("set_external_status");

export const getLogLevel = callable<[], LogLevel>("get_log_level");
export const setLogLevel = callable<[LogLevel], [boolean, string]>("set_log_level");
export const getLogFiles = callable<[], LogFileInfo[]>("get_log_files");
export const getLogContent = callable<[string, number?], [boolean, LogContent | null, string]>("get_log_content");
