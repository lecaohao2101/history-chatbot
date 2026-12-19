// Lazy-loaded entry for the CopilotKit transport, so the CopilotKit bundle is only
// downloaded when VITE_COPILOT_RUNTIME_URL is set.
import CopilotChatProvider from "./CopilotChatProvider";
import useCopilotTransport from "./useCopilotTransport";

function WithTransport({ render }) {
  const transport = useCopilotTransport();
  return render(transport);
}

/** `render(transport)` returns the chat UI that sends messages through CopilotKit. */
export default function CopilotChatLayout({ render }) {
  return (
    <CopilotChatProvider>
      <WithTransport render={render} />
    </CopilotChatProvider>
  );
}
