import { spawn } from "node:child_process";
import { fileURLToPath } from "node:url";

const receiver = fileURLToPath(new URL("../hooks/capture.py", import.meta.url));
const tools = new Set(["read", "write", "edit", "multiedit", "apply_patch", "bash"]);

function fields(tool, args) {
  if (tool === "bash") return {};
  if (tool === "apply_patch") return { patchText: args?.patchText };
  return { filePath: args?.filePath };
}

export default async function LiveCodeMap({ directory }) {
  function capture(event, session, tool, args, prompt, turn) {
    return new Promise(resolve => {
      const message = JSON.stringify({
        cwd: directory,
        hook_event_name: event,
        session_id: session,
        tool_name: tool,
        tool_input: tool ? fields(tool, args) : undefined,
        prompt,
        turn_id: turn,
      });
      if (Buffer.byteLength(message) > 2_000_000) {
        resolve();
        return;
      }
      const child = spawn("python3", ["-B", receiver, "opencode"], {
        stdio: ["pipe", "ignore", "ignore"],
        timeout: 1800,
      });
      child.on("error", resolve);
      child.on("close", resolve);
      child.stdin.on("error", () => {});
      child.stdin.end(message);
    });
  }

  return {
    "chat.message": async (input, output) => {
      const text = (output.parts || []).filter(part => part.type === "text" && !part.synthetic)
        .map(part => part.text).join(" ").replace(/\s+/gu, " ").trim();
      await capture("UserPromptSubmit", input.sessionID, undefined, undefined,
        Array.from(text).slice(0, 160).join(""), output.message?.id || input.messageID);
    },
    "tool.execute.before": async (input, output) => {
      if (tools.has(input.tool)) await capture("PreToolUse", input.sessionID, input.tool, output.args);
    },
    "tool.execute.after": async input => {
      if (tools.has(input.tool)) await capture("PostToolUse", input.sessionID, input.tool, input.args);
    },
    event: async ({ event }) => {
      const data = event.properties;
      if (event.type === "session.created") await capture("SessionStart", data.info.id);
      if (event.type === "session.idle") await capture("SessionIdle", data.sessionID);
      if (event.type === "session.deleted") await capture("SessionEnd", data.info.id);
    },
  };
}
