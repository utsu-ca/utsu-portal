#!/usr/bin/env node
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { McpServer } from "@modelcontextprotocol/sdk/server/mcp.js";
import { StdioServerTransport } from "@modelcontextprotocol/sdk/server/stdio.js";
import { z } from "zod";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
// Resolves <workspace-root>/secrets/dev.env assuming script is in .vscode/mcp/
const envPath = path.resolve(__dirname, "../../secrets/dev.env");

if (!process.env.OPENROUTER_API_KEY && fs.existsSync(envPath)) {
  const envContent = fs.readFileSync(envPath, "utf8");
  for (const line of envContent.split(/\r?\n/)) {
    const match = line.match(/^\s*(?:export\s+)?OPENROUTER_API_KEY\s*=\s*(.*)?\s*$/);
    if (match) {
      process.env.OPENROUTER_API_KEY = match[1].replace(/^(['"])(.*)\1$/, "$2").trim();
      break;
    }
  }
}

const API_KEY = process.env.OPENROUTER_API_KEY;
if (!API_KEY) {
  console.error(`Missing OPENROUTER_API_KEY (checked process.env and ${envPath})`);
  process.exit(1);
}


const server = new McpServer({
  name: "openrouter-bridge",
  version: "1.0.0",
});

server.tool(
  "ask_openrouter",
  "Delegate a subtask, code review, or research query to any model on OpenRouter.",
  {
    model: z
      .string()
      .describe(
        "OpenRouter model ID (e.g., 'anthropic/claude-haiku-4.5', 'google/gemini-2.5-pro', 'deepseek/deepseek-r1')"
      ),
    prompt: z.string().describe("The task or question for the subagent model"),
    system_prompt: z
      .string()
      .optional()
      .describe("Optional role or instructions for the subagent"),
    web_search: z
      .boolean()
      .optional()
      .default(false)
      .describe("Enable OpenRouter server-side web search and fetch tools"),
  },
  async ({ model, prompt, system_prompt, web_search }) => {
    const tools = web_search
      ? [{ type: "openrouter:web_search" }, { type: "openrouter:web_fetch" }]
      : undefined;

    const response = await fetch("https://openrouter.ai/api/v1/responses", {
      method: "POST",
      headers: {
        Authorization: `Bearer ${API_KEY}`,
        "Content-Type": "application/json",
        "HTTP-Referer": "https://vscode.dev",
        "X-Title": "VS Code Copilot MCP Bridge",
      },
      body: JSON.stringify({
        model,
        instructions: system_prompt,
        input: prompt,
        ...(tools ? { tools } : {}),
      }),
    });

    if (!response.ok) {
      const errText = await response.text();
      return {
        isError: true,
        content: [{ type: "text", text: `OpenRouter error (${response.status}): ${errText}` }],
      };
    }

    const data = await response.json();
    const reply =
      data.output_text ||
      data.output?.flatMap((o) => o.content?.map((c) => c.text) || []).join("\n") ||
      JSON.stringify(data);

    return {
      content: [{ type: "text", text: reply }],
    };
  }
);

const transport = new StdioServerTransport();
await server.connect(transport);
