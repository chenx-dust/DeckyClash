export enum EnhancedMode {
  RedirHost = "redir-host",
  FakeIp = "fake-ip",
}

export enum ResourceType {
  PLUGIN = "plugin",
  CORE = "core",
}

export interface Config {
  status: boolean,
  current: string | null,
  secret: string,
  override_dns: boolean,
  enhanced_mode: EnhancedMode,
  allow_remote_access: boolean,
  dashboard: string | null,
  controller_port: number,
  autostart: boolean,
  skip_steam_download: boolean,
  log_level: LogLevel,
}

export interface WebDAVConfig {
  url: string,
  username: string,
  password: string,
}

export enum LogLevel {
  DEBUG = "DEBUG",
  INFO = "INFO",
  WARNING = "WARNING",
  ERROR = "ERROR",
  CRITICAL = "CRITICAL",
}

export const normalizeLogLevel = (level: unknown): LogLevel =>
  Object.values(LogLevel).includes(level as LogLevel)
    ? (level as LogLevel)
    : LogLevel.INFO;

export interface LogFileInfo {
  name: string;
  size: number;
  mtime: number;
  is_current: boolean;
  is_core: boolean;
}

export interface LogContent {
  name: string;
  content: string;
  line_count: number;
  size: number;
  truncated: boolean;
}
