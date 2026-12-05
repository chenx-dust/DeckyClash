import { GiCat } from "react-icons/gi";

export const TIPS_TIMEOUT = 5000;
export const DeckyClashIcon = GiCat;

export const CONFIG_STORAGE_KEY = "decky-clash-config";

export const getLocalConfig = () =>
  JSON.parse(window.localStorage.getItem(CONFIG_STORAGE_KEY) || "{}");

export const patchLocalConfig = (key: string, data: any) => {
  const config = getLocalConfig();
  config[key] = data;
  window.localStorage.setItem(CONFIG_STORAGE_KEY, JSON.stringify(config));
};
