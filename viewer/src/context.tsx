import { createContext, useContext } from "react";
import type { Browser } from "./api/browser";

const BrowserContext = createContext<Browser | null>(null);
export const BrowserProvider = BrowserContext.Provider;

/** The Browser that answers the viewer's requests */
export function useBrowser(): Browser {
  const browser = useContext(BrowserContext);
  if (!browser) throw new Error("There is no BrowserProvider above this component");
  return browser;
}
