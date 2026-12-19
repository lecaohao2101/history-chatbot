import { CopilotKitProvider } from "@copilotkit/react-core/v2";
import { COPILOT_AGENT_ID, COPILOT_RUNTIME_URL, copilotHeaders } from "./config";

/** Connects the app to the CopilotKit runtime (runtime/server.mjs). */
export default function CopilotChatProvider({ children }) {
  return (
    <CopilotKitProvider
      runtimeUrl={COPILOT_RUNTIME_URL}
      headers={copilotHeaders}
      agentId={COPILOT_AGENT_ID}
    >
      {children}
    </CopilotKitProvider>
  );
}
