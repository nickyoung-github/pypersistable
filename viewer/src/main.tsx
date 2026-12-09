import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { HttpBrowser } from "./api/browser";
import { App } from "./App";
import { BrowserProvider } from "./context";
import "./styles.css";

const queries = new QueryClient({ defaultOptions: { queries: { staleTime: 30_000, retry: false } } });

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <QueryClientProvider client={queries}>
      <BrowserProvider value={new HttpBrowser()}>
        <App />
      </BrowserProvider>
    </QueryClientProvider>
  </StrictMode>,
);
