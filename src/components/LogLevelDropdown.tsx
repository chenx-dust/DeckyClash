import { toaster } from "@decky/api";
import { DropdownItem, DropdownOption } from "@decky/ui";
import { t } from "i18next";
import { FC, useEffect, useRef } from "react";

import { backend, LogLevel } from "../backend";
import { DeckyClashIcon, patchLocalConfig } from "../global";
import { L } from "../i18n";

const LOG_LEVEL_OPTIONS: DropdownOption[] = Object.values(LogLevel).map((level) => ({
  label: level,
  data: level,
}));

export interface LogLevelDropdownProps {
  value: LogLevel;
  onChange: (level: LogLevel) => void;
  onUpdated?: (level: LogLevel) => void;
}

export const LogLevelDropdown: FC<LogLevelDropdownProps> = ({
  value,
  onChange,
  onUpdated,
}) => {
  const mountedRef = useRef(true);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
    };
  }, []);

  const handleChange = async (option: DropdownOption) => {
    const nextLevel = option.data as LogLevel;
    if (nextLevel === value)
      return;
    const prevLevel = value;
    onChange(nextLevel);
    try {
      const [success, error] = await backend.setLogLevel(nextLevel);
      if (!success) {
        if (mountedRef.current)
          onChange(prevLevel);
        toaster.toast({
          title: t(L.LOG_LEVEL_UPDATE_FAILED),
          body: error,
          icon: <DeckyClashIcon />,
        });
        return;
      }
      patchLocalConfig("log_level", nextLevel);
      if (mountedRef.current)
        onUpdated?.(nextLevel);
    } catch (e) {
      if (mountedRef.current)
        onChange(prevLevel);
      toaster.toast({
        title: t(L.LOG_LEVEL_UPDATE_FAILED),
        body: e instanceof Error ? e.message : String(e),
        icon: <DeckyClashIcon />,
      });
    }
  };

  return (
    <DropdownItem
      label={t(L.LOG_LEVEL)}
      description={t(L.LOG_LEVEL_DESC)}
      rgOptions={LOG_LEVEL_OPTIONS}
      selectedOption={value}
      onChange={handleChange}
    />
  );
};
