import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { HttpExplorer } from "./api/explorer";
import { App } from "./App";
import { ExplorerProvider } from "./context";
import "./styles.css";

const queries = new QueryClient({ defaultOptions: { queries: { staleTime: 30_000, retry: false } } });

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <QueryClientProvider client={queries}>
      <ExplorerProvider value={new HttpExplorer()}>
        <App />
      </ExplorerProvider>
    </QueryClientProvider>
  </StrictMode>,
);
