import { createContext, useContext } from "react";
import type { Explorer } from "./api/explorer";

const ExplorerContext = createContext<Explorer | null>(null);
export const ExplorerProvider = ExplorerContext.Provider;

/** The Explorer that answers the viewer's requests */
export function useExplorer(): Explorer {
  const explorer = useContext(ExplorerContext);
  if (!explorer) throw new Error("There is no ExplorerProvider above this component");
  return explorer;
}
