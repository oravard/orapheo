// AIVoiceControl's own MCP server inside VS Code / VSCodium: the voice assistant joins it at
// http://127.0.0.1:<port>/mcp (Streamable HTTP) with the token the assistant wrote when it
// installed this extension (« vscode-token » in its configuration folder). No token file: no
// server (the extension does nothing until the assistant sets it up).
//
// Every window runs its own copy of the extension; one address only: the window last in front
// holds it. A window coming in front asks the holder to let it go (POST /aivc/handover), then
// listens; the assistant, finding its session unknown, joins again.

import { randomUUID, timingSafeEqual } from "crypto";
import * as fs from "fs";
import * as http from "http";
import * as os from "os";
import * as path from "path";
import * as vscode from "vscode";
import { McpServer } from "@modelcontextprotocol/sdk/server/mcp.js";
import { StreamableHTTPServerTransport } from "@modelcontextprotocol/sdk/server/streamableHttp.js";
import { isInitializeRequest } from "@modelcontextprotocol/sdk/types.js";
import { z } from "zod";
import * as tools from "./tools";

const VERSION = "0.1.3";
const MAX_BODY = 4 * 1024 * 1024;
const LISTEN_TRIES = 20;
const LISTEN_WAIT_MS = 100;

let log: vscode.OutputChannel;

function say(message: string): void {
  log?.appendLine(`${new Date().toISOString()} ${message}`);
}

/** The assistant's configuration folder (its appdirs.config_dir). */
export function configDir(): string {
  const xdg = process.env.XDG_CONFIG_HOME;
  if (xdg) return path.join(xdg, "aivoicecontrol");
  if (process.platform === "win32")
    return path.join(process.env.APPDATA ?? path.join(os.homedir(), "AppData", "Roaming"), "aivoicecontrol");
  if (process.platform === "darwin") return path.join(os.homedir(), "Library", "Application Support", "aivoicecontrol");
  return path.join(os.homedir(), ".config", "aivoicecontrol");
}

function tokenFile(): string {
  return process.env.AIVC_VSCODE_TOKEN_FILE || path.join(configDir(), "vscode-token");
}

function readToken(): string | undefined {
  try {
    const token = fs.readFileSync(tokenFile(), "utf8").trim();
    return token.length >= 16 ? token : undefined;
  } catch {
    return undefined;
  }
}

function port(): number {
  const env = Number(process.env.AIVC_VSCODE_PORT);
  if (env > 0) return env;
  return vscode.workspace.getConfiguration("aivoicecontrol").get<number>("port", 8767);
}

function authorized(req: http.IncomingMessage, token: string): boolean {
  const header = req.headers.authorization ?? "";
  const given = header.startsWith("Bearer ") ? header.slice(7).trim() : String(req.headers["x-aivc-token"] ?? "");
  const a = Buffer.from(given);
  const b = Buffer.from(token);
  return a.length === b.length && timingSafeEqual(a, b);
}

/** Only this computer, by its own name: a web page's request (DNS rebinding) is refused. */
function localRequest(req: http.IncomingMessage, listening: number): boolean {
  const host = (req.headers.host ?? "").toLowerCase();
  const allowed = [`127.0.0.1:${listening}`, `localhost:${listening}`, `[::1]:${listening}`];
  return allowed.includes(host) && !req.headers.origin;
}

async function body(req: http.IncomingMessage): Promise<unknown> {
  const chunks: Buffer[] = [];
  let size = 0;
  for await (const chunk of req) {
    size += (chunk as Buffer).length;
    if (size > MAX_BODY) throw new Error("request too large");
    chunks.push(chunk as Buffer);
  }
  const text = Buffer.concat(chunks).toString("utf8");
  return text ? JSON.parse(text) : undefined;
}

function reply(res: http.ServerResponse, status: number, message: string, code = -32000): void {
  if (res.headersSent) return;
  res.writeHead(status, { "Content-Type": "application/json" });
  res.end(JSON.stringify({ jsonrpc: "2.0", error: { code, message }, id: null }));
}

// --- the tools, as the assistant's model sees them --------------------------------------------

const INSTRUCTIONS =
  "Outils de l'éditeur de code (VS Code / VSCodium) de la fenêtre au premier plan : ils lisent le " +
  "fichier entier, pas seulement ce qui est affiché. Commencer par editor_state (fichier actif, " +
  "curseur, sélection). Pour modifier : editor_read pour avoir le texte exact, puis " +
  "editor_propose_edit (old_text copié tel quel, retraits compris, et assez long pour être unique) : " +
  "la proposition s'affiche dans la vue de différences de l'éditeur, rien n'est appliqué, et la demande " +
  "se termine là. L'utilisateur la regarde, peut y écarter des modifications (flèche de la marge), puis " +
  "dit dans une demande suivante « valide » (editor_apply_edit) ou « abandonne » (editor_discard_edit), " +
  "ou clique le bouton de la vue. La modification appliquée n'est pas enregistrée : editor_save " +
  "seulement si l'utilisateur dit « enregistre » ou « sauvegarde ».";

const READ = { readOnlyHint: true, destructiveHint: false, openWorldHint: false };

function text(result: string) {
  return { content: [{ type: "text" as const, text: result }] };
}

function guarded<A>(fn: (args: A) => Promise<string> | string) {
  return async (args: A) => {
    try {
      return text(await fn(args));
    } catch (exc) {
      const message = exc instanceof tools.ToolError ? exc.message : `Erreur de l'éditeur : ${String(exc)}`;
      if (!(exc instanceof tools.ToolError)) say(`tool failed: ${String((exc as Error)?.stack ?? exc)}`);
      return { content: [{ type: "text" as const, text: message }], isError: true };
    }
  };
}

const FILE = z
  .string()
  .optional()
  .describe("fichier visé (chemin, ~/… ou relatif au dossier de la fenêtre) ; absent : le fichier actif");

const PROPOSAL = z
  .number()
  .int()
  .min(1)
  .optional()
  .describe("numéro de la proposition ; absent : celle dont la vue de différences est au premier plan");

function buildServer(): McpServer {
  const server = new McpServer({ name: "vscode", version: VERSION }, { instructions: INSTRUCTIONS });
  server.registerTool(
    "editor_state",
    {
      description:
        "État de l'éditeur : dossiers de la fenêtre, fichier actif (langage, nombre de lignes, " +
        "modifications non enregistrées), curseur, texte sélectionné, lignes visibles, autres fichiers ouverts.",
      annotations: READ,
    },
    guarded(() => tools.editorState()),
  );
  server.registerTool(
    "editor_read",
    {
      description: "Lire le texte d'un fichier ouvert (ou du dossier de la fenêtre), lignes numérotées.",
      inputSchema: {
        file: FILE,
        start_line: z.number().int().min(1).optional().describe("première ligne (défaut 1)"),
        end_line: z.number().int().min(1).optional().describe("dernière ligne (défaut : la fin)"),
      },
      annotations: READ,
    },
    guarded((a: { file?: string; start_line?: number; end_line?: number }) =>
      tools.readEditor(a.file, a.start_line, a.end_line),
    ),
  );
  server.registerTool(
    "editor_propose_edit",
    {
      description:
        "Proposer une modification d'un fichier : montrée à l'utilisateur dans la vue de différences " +
        "de l'éditeur, rien n'est encore changé. Chaque old_text doit se trouver une seule fois, tel quel.",
      inputSchema: {
        edits: z
          .array(
            z.object({
              old_text: z.string().describe("texte actuel exact à remplacer (copié de editor_read, sans les numéros de ligne)"),
              new_text: z.string().describe("texte qui le remplace (vide : le supprimer)"),
            }),
          )
          .min(1)
          .describe("remplacements, appliqués ensemble"),
        file: FILE,
      },
      annotations: { readOnlyHint: false, destructiveHint: false, openWorldHint: false },
    },
    guarded((a: { edits: tools.Replacement[]; file?: string }) => tools.proposeEdit(a.edits, a.file)),
  );
  server.registerTool(
    "editor_apply_edit",
    {
      description:
        "Appliquer une proposition dans l'éditeur, sans enregistrer (annulable par Ctrl+Z) : ce qui reste " +
        "dans la vue de différences (l'utilisateur a pu y écarter des modifications). Seulement quand sa " +
        "demande le dit (« valide », « applique », « accepte »), jamais dans celle qui a fait la proposition.",
      inputSchema: { proposal: PROPOSAL },
      annotations: { readOnlyHint: false, destructiveHint: true, openWorldHint: false },
    },
    guarded((a: { proposal?: number }) => tools.applyEdit(a.proposal)),
  );
  server.registerTool(
    "editor_discard_edit",
    {
      description: "Abandonner une proposition : sa vue de différences se ferme, le fichier reste inchangé.",
      inputSchema: { proposal: PROPOSAL },
      annotations: { readOnlyHint: false, destructiveHint: false, openWorldHint: false },
    },
    guarded((a: { proposal?: number }) => tools.discardEdit(a.proposal)),
  );
  server.registerTool(
    "editor_diagnostics",
    {
      description: "Erreurs et avertissements que l'éditeur signale dans un fichier (compilateur, analyseur).",
      inputSchema: { file: FILE },
      annotations: READ,
    },
    guarded(async (a: { file?: string }) => tools.diagnostics(await tools.documentFor(a.file))),
  );
  server.registerTool(
    "editor_open",
    {
      description: "Ouvrir un fichier dans l'éditeur, éventuellement à une ligne.",
      inputSchema: {
        file: z.string().describe("chemin du fichier (~/… ou relatif au dossier de la fenêtre)"),
        line: z.number().int().min(1).optional().describe("ligne à montrer"),
      },
      annotations: { readOnlyHint: true, destructiveHint: false, openWorldHint: false },
    },
    guarded((a: { file: string; line?: number }) => tools.openFile(a.file, a.line)),
  );
  server.registerTool(
    "editor_save",
    {
      description: "Enregistrer un fichier modifié. Seulement quand l'utilisateur dit « enregistre » ou « sauvegarde ».",
      inputSchema: { file: FILE },
      annotations: { readOnlyHint: false, destructiveHint: true, openWorldHint: false },
    },
    guarded((a: { file?: string }) => tools.saveFile(a.file)),
  );
  return server;
}

// --- the address, held by the window last in front ---------------------------------------------

class Holder {
  private server: http.Server | undefined;
  private sessions = new Map<string, StreamableHTTPServerTransport>();
  private listening = 0;
  private busy: Promise<void> = Promise.resolve();
  private status: vscode.StatusBarItem;

  constructor() {
    this.status = vscode.window.createStatusBarItem(vscode.StatusBarAlignment.Right, 0);
    this.status.text = "$(unmute) Assistant";
    this.status.tooltip = "L'assistant vocal pilote l'éditeur de cette fenêtre";
  }

  get holding(): boolean {
    return this.server !== undefined;
  }

  /** Take the address: ask the window holding it to let it go, then listen. */
  claim(askHolder: boolean): Promise<void> {
    this.busy = this.busy.then(() => this.doClaim(askHolder)).catch((exc) => say(`claim failed: ${exc}`));
    return this.busy;
  }

  release(): Promise<void> {
    this.busy = this.busy.then(() => this.doRelease()).catch((exc) => say(`release failed: ${exc}`));
    return this.busy;
  }

  private async doClaim(askHolder: boolean): Promise<void> {
    if (this.server) return;
    const token = readToken();
    if (!token) {
      say(`no token in ${tokenFile()}: the assistant has not set this extension up, nothing served`);
      return;
    }
    const wanted = port();
    if (askHolder) await handover(wanted, token);
    for (let attempt = 0; attempt < (askHolder ? LISTEN_TRIES : 1); attempt++) {
      const server = http.createServer((req, res) => void this.handle(req, res));
      try {
        await new Promise<void>((resolve, reject) => {
          server.once("error", reject);
          server.listen(wanted, "127.0.0.1", () => resolve());
        });
      } catch (exc) {
        server.close();
        if ((exc as NodeJS.ErrnoException).code !== "EADDRINUSE") throw exc;
        await new Promise((r) => setTimeout(r, LISTEN_WAIT_MS));
        continue;
      }
      this.server = server;
      this.listening = wanted;
      this.status.show();
      say(`serving the voice assistant at http://127.0.0.1:${wanted}/mcp`);
      return;
    }
    say(`port ${wanted} taken: another window (or program) holds it`);
  }

  private async doRelease(): Promise<void> {
    const server = this.server;
    if (!server) return;
    this.server = undefined;
    this.status.hide();
    for (const transport of this.sessions.values()) await transport.close().catch(() => undefined);
    this.sessions.clear();
    await new Promise<void>((resolve) => {
      server.close(() => resolve());
      server.closeAllConnections?.();
    });
    say("address let go");
  }

  private async handle(req: http.IncomingMessage, res: http.ServerResponse): Promise<void> {
    try {
      const token = readToken();
      if (!localRequest(req, this.listening)) return reply(res, 403, "local requests only");
      if (!token || !authorized(req, token)) return reply(res, 401, "unauthorized");
      const url = new URL(req.url ?? "/", "http://127.0.0.1");
      if (url.pathname === "/aivc/handover" && req.method === "POST") {
        res.writeHead(200).end("ok");
        void this.release();
        return;
      }
      if (url.pathname !== "/mcp") return reply(res, 404, "not found");
      const sessionId = req.headers["mcp-session-id"];
      const parsed = req.method === "POST" ? await body(req) : undefined;
      let transport = typeof sessionId === "string" ? this.sessions.get(sessionId) : undefined;
      if (!transport) {
        // A session this window does not know (reloaded, or the address taken by another
        // window): as the SDK says it, for the client to join again.
        if (sessionId || req.method !== "POST" || !isInitializeRequest(parsed))
          return reply(res, 404, "Session not found", -32001);
        const created = new StreamableHTTPServerTransport({
          sessionIdGenerator: () => randomUUID(),
          onsessioninitialized: (id) => {
            this.sessions.set(id, created);
          },
        });
        created.onclose = () => {
          if (created.sessionId) this.sessions.delete(created.sessionId);
        };
        await buildServer().connect(created);
        transport = created;
      }
      await transport.handleRequest(req, res, parsed);
    } catch (exc) {
      say(`request failed: ${String((exc as Error)?.stack ?? exc)}`);
      reply(res, 500, "internal error");
    }
  }

  dispose(): void {
    void this.release();
    this.status.dispose();
  }
}

/** Ask the window holding the address to let it go (nothing there: nothing to do). */
async function handover(at: number, token: string): Promise<void> {
  await new Promise<void>((resolve) => {
    const req = http.request(
      { host: "127.0.0.1", port: at, path: "/aivc/handover", method: "POST", timeout: 1000, headers: { authorization: `Bearer ${token}` } },
      (res) => {
        res.resume();
        res.on("end", () => resolve());
      },
    );
    req.on("error", () => resolve());
    req.on("timeout", () => {
      req.destroy();
      resolve();
    });
    req.end();
  });
}

let holder: Holder | undefined;

export function activate(context: vscode.ExtensionContext): void {
  log = vscode.window.createOutputChannel("AIVoiceControl");
  context.subscriptions.push(log);
  context.subscriptions.push(
    vscode.workspace.registerFileSystemProvider(tools.PROPOSAL_SCHEME, new tools.ProposalFiles(), { isCaseSensitive: true }),
  );
  tools.followEditors(context);
  tools.followProposals(context);
  // The diff view's buttons: the user accepts or sets aside the proposal without a word
  const button = (fn: () => Promise<string>) => async () => {
    try {
      await fn();
    } catch (exc) {
      void vscode.window.showWarningMessage(exc instanceof tools.ToolError ? exc.message : String(exc));
    }
  };
  context.subscriptions.push(
    vscode.commands.registerCommand("aivoicecontrol.applyProposal", button(() => tools.applyEdit())),
    vscode.commands.registerCommand("aivoicecontrol.discardProposal", button(() => tools.discardEdit())),
  );
  holder = new Holder();
  context.subscriptions.push(holder);
  context.subscriptions.push(
    vscode.window.onDidChangeWindowState((state) => {
      if (state.focused && !holder?.holding) void holder?.claim(true);
    }),
  );
  // In front: take the address; behind: only if free (some window must answer).
  void holder.claim(vscode.window.state.focused);
}

export async function deactivate(): Promise<void> {
  await holder?.release();
}
