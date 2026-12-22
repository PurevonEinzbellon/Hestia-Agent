// Adapt the local CLI instead of letting a background watcher rebuild without SCIP.
const { execFile } = require("node:child_process");
const { promisify } = require("node:util");
const { join } = require("node:path");
const { McpServer } = require("@modelcontextprotocol/sdk/server/mcp.js");
const { StdioServerTransport } = require("@modelcontextprotocol/sdk/server/stdio.js");
const { z } = require("zod");

const server = new McpServer(
  { name: "hestia-spannercg", version: "1.0.0" },
  { instructions: "Use spannercg_lookup for Hestia call paths before editing. Local CLI refreshes Python SCIP on change. Check source, SQL, contract JSON and tests separately." },
);
const run = promisify(execFile);
const annotations = { readOnlyHint: true, openWorldHint: false };
const target = z.string().trim().min(1).max(512).regex(/^(?![-/])[^\x00\r\n]+$/);

async function lookup(args) {
  try {
    const { stdout } = await run(join(__dirname, "graph"), args, {
      timeout: 82000, maxBuffer: 1024 * 1024,
    });
    return { content: [{ type: "text", text: stdout.trim() || "No indexed match." }] };
  } catch (error) {
    return {
      isError: true,
      content: [{ type: "text", text: error.stderr?.trim() || "Local graph unavailable; check source directly." }],
    };
  }
}

server.registerTool("spannercg_lookup", {
  description: "Fast local SpannerCG symbol search (query), source (node), callers, callees, impact or affected Python tests. Prefer qualified symbols. For affected, supply a repo-relative file. Not proof of test coverage.",
  inputSchema: {
    mode: z.enum(["query", "node", "callers", "callees", "impact", "affected"]),
    target,
    depth: z.number().int().min(1).max(10).optional().describe("impact: default 4; affected: default 1"),
  },
  annotations,
}, ({ mode, target, depth }) =>
  lookup(depth ? [mode, target, "--depth", String(depth)] : [mode, target]));

server.registerTool("spannercg_explore", {
  description: "Broader Hestia source context via SpannerCG explore. Use symbol names, not conversational questions. Prefer lookup for a single symbol.",
  inputSchema: { query: target },
  annotations,
}, ({ query }) => lookup(["explore", query]));

server.connect(new StdioServerTransport()).catch((error) => {
  console.error(error.message);
  process.exitCode = 1;
});
