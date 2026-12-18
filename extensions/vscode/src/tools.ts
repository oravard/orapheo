// The editor as the voice assistant sees it: the active editor, its selection, and edits proposed
// as a diff in the editor's own diff view, applied to the buffer (undoable, not saved) only when
// the assistant says the user accepted.
//
// Paths are shown with « ~ » for the home folder: the assistant never sends the user's name to
// its language model.

import * as os from "os";
import * as path from "path";
import * as vscode from "vscode";

export const PROPOSAL_SCHEME = "aivc-proposal";
const MAX_READ_LINES = 1500;
const MAX_READ_CHARS = 120_000;
const MAX_SELECTION_CHARS = 4000;
const MAX_DIAGNOSTICS = 60;
const MAX_TABS = 30;

export class ToolError extends Error {}

const home = os.homedir();

export function shown(fsPath: string): string {
  if (fsPath === home) return "~";
  if (fsPath.startsWith(home + path.sep)) return "~" + fsPath.slice(home.length).split(path.sep).join("/");
  return fsPath;
}

function expand(p: string): string {
  const trimmed = p.trim();
  if (trimmed === "~") return home;
  if (trimmed.startsWith("~/") || trimmed.startsWith("~\\")) return path.join(home, trimmed.slice(2));
  return trimmed;
}

function label(doc: vscode.TextDocument): string {
  return doc.uri.scheme === "file" ? shown(doc.uri.fsPath) : doc.isUntitled ? `${doc.fileName} (sans nom)` : doc.uri.toString();
}

function sameFile(doc: vscode.TextDocument, wanted: string): boolean {
  if (doc.uri.scheme !== "file") return doc.isUntitled && doc.fileName === wanted;
  const a = path.normalize(doc.uri.fsPath);
  const b = path.normalize(wanted);
  return process.platform === "win32" ? a.toLowerCase() === b.toLowerCase() : a === b;
}

/** The document a tool works on: ``file`` (an open document, or a file of the window's folders),
 * else the active editor's. */
export async function documentFor(file?: string): Promise<vscode.TextDocument> {
  if (!file || !file.trim()) {
    const editor = activeEditor();
    if (!editor) throw new ToolError("Aucun fichier n'est ouvert dans l'éditeur de cette fenêtre.");
    return editor.document;
  }
  const wanted = expand(file);
  const open = vscode.workspace.textDocuments.find((d) => sameFile(d, wanted) || label(d) === file.trim());
  if (open) return open;
  const absolute = path.isAbsolute(wanted);
  const folders = vscode.workspace.workspaceFolders ?? [];
  const candidates = absolute ? [wanted] : folders.map((f) => path.join(f.uri.fsPath, wanted));
  for (const candidate of candidates) {
    const inside = folders.some((f) => {
      const rel = path.relative(f.uri.fsPath, candidate);
      return rel !== "" && !rel.startsWith("..") && !path.isAbsolute(rel);
    });
    if (!inside) continue;
    try {
      return await vscode.workspace.openTextDocument(vscode.Uri.file(candidate));
    } catch {
      // not there: the next candidate
    }
  }
  throw new ToolError(
    `« ${file} » n'est ni ouvert dans cette fenêtre ni dans ses dossiers. editor_state donne les fichiers ouverts ; editor_open ouvre un fichier.`,
  );
}

// The last text editor in front: the diff view, or a focus elsewhere, leaves no active editor.
let lastEditor: vscode.TextEditor | undefined;

/** The editor of the file in front; in a proposal's diff view, the file it changes. */
function activeEditor(): vscode.TextEditor | undefined {
  const editor = vscode.window.activeTextEditor;
  if (editor && editor.document.uri.scheme !== PROPOSAL_SCHEME) return editor;
  return lastEditor;
}

/** The proposal whose diff view is in front, if any: its tab is the active one (either side of
 * the diff may have the focus). */
export function proposalInFront(): Proposal | undefined {
  const tab = vscode.window.tabGroups.activeTabGroup.activeTab;
  if (tab?.input instanceof vscode.TabInputTextDiff) return proposalOf(tab.input.modified);
  const uri = vscode.window.activeTextEditor?.document.uri;
  return uri ? proposalOf(uri) : undefined;
}

/** The proposal a tool means: its number, else the one in front, else the only one waiting. */
function proposalMeant(id?: number): Proposal {
  if (id !== undefined) {
    const p = proposals.get(id);
    if (!p) throw new ToolError(`Pas de proposition n° ${id} en attente (déjà appliquée, abandonnée ou remplacée).`);
    return p;
  }
  const inFront = proposalInFront();
  if (inFront) return inFront;
  const waiting = [...proposals.values()];
  if (waiting.length === 1) return waiting[0];
  if (!waiting.length) throw new ToolError("Aucune proposition en attente (déjà appliquée, abandonnée ou jamais faite).");
  throw new ToolError(
    `${waiting.length} propositions en attente, aucune au premier plan : ` +
      `${waiting.map((p) => `n° ${p.id} (${label(p.doc)})`).join(", ")} ; donner son numéro.`,
  );
}

export function followEditors(context: vscode.ExtensionContext): void {
  lastEditor = vscode.window.activeTextEditor;
  context.subscriptions.push(
    vscode.window.onDidChangeActiveTextEditor((editor) => {
      if (editor && editor.document.uri.scheme !== PROPOSAL_SCHEME) lastEditor = editor;
    }),
  );
}

// --- reading ---------------------------------------------------------------------------------

export function editorState(): string {
  const lines: string[] = [];
  const folders = (vscode.workspace.workspaceFolders ?? []).map((f) => shown(f.uri.fsPath));
  lines.push(folders.length ? `Dossiers de la fenêtre : ${folders.join(", ")}` : "Aucun dossier ouvert dans cette fenêtre.");
  const editor = activeEditor();
  const shownProposal = proposalInFront();
  if (shownProposal) lines.push(`Devant : la vue de différences de la proposition n° ${shownProposal.id}.`);
  if (!editor) {
    lines.push("Aucun fichier actif.");
  } else {
    const doc = editor.document;
    lines.push(
      `Fichier actif : ${label(doc)} (${doc.languageId}), ${doc.lineCount} lignes` +
        (doc.isDirty ? ", modifications non enregistrées" : ""),
    );
    const cursor = editor.selection.active;
    lines.push(`Curseur : ligne ${cursor.line + 1}, colonne ${cursor.character + 1}`);
    const selection = editor.selection;
    if (!selection.isEmpty) {
      let text = doc.getText(selection);
      const cut = text.length > MAX_SELECTION_CHARS;
      if (cut) text = text.slice(0, MAX_SELECTION_CHARS);
      lines.push(
        `Sélection : ligne ${selection.start.line + 1} colonne ${selection.start.character + 1} à ligne ` +
          `${selection.end.line + 1} colonne ${selection.end.character + 1}${cut ? " (début seulement)" : ""} :`,
      );
      lines.push("<<<", text, ">>>");
    } else {
      lines.push("Pas de sélection.");
    }
    const visible = shownProposal ? undefined : editor.visibleRanges[0];
    if (visible) lines.push(`Lignes visibles à l'écran : ${visible.start.line + 1} à ${visible.end.line + 1}`);
  }
  const others = vscode.workspace.textDocuments.filter(
    (d) => !d.isClosed && d.uri.scheme === "file" && d !== editor?.document,
  );
  const tabs = vscode.window.tabGroups.all.flatMap((g) => g.tabs);
  const open = tabs
    .map((t) => (t.input instanceof vscode.TabInputText ? t.input.uri : undefined))
    .filter((u): u is vscode.Uri => !!u && u.scheme === "file" && u.toString() !== editor?.document.uri.toString());
  const names = open.slice(0, MAX_TABS).map((u) => {
    const doc = others.find((d) => d.uri.toString() === u.toString());
    return shown(u.fsPath) + (doc?.isDirty ? " (modifié)" : "");
  });
  if (names.length) lines.push(`Autres fichiers ouverts : ${names.join(", ")}${open.length > MAX_TABS ? "…" : ""}`);
  const pending = [...proposals.values()].map((p) => {
    const inView = new Set(hunksOf(p, proposedText(p)).flatMap((h) => h.numbers));
    const aside = p.edits.map((_, k) => k + 1).filter((n) => !inView.has(n));
    return (
      `n° ${p.id} (${label(p.doc)}, ${p.edits.length} ${plural(p.edits.length, "modification")}` +
      `${aside.length ? `, écartée(s) dans la vue : ${listed(aside)}` : ""})`
    );
  });
  if (pending.length) lines.push(`Propositions en attente : ${pending.join(", ")}`);
  return lines.join("\n");
}

export async function readEditor(file?: string, startLine?: number, endLine?: number): Promise<string> {
  const doc = await documentFor(file);
  const total = doc.lineCount;
  const start = Math.max(1, Math.min(startLine ?? 1, total));
  let end = Math.min(total, endLine ?? total);
  if (end < start) throw new ToolError(`Lignes ${start} à ${end} : la fin est avant le début (${total} lignes).`);
  const out: string[] = [];
  let chars = 0;
  const width = String(end).length;
  for (let i = start; i <= end; i++) {
    const text = doc.lineAt(i - 1).text;
    if (out.length >= MAX_READ_LINES || chars + text.length > MAX_READ_CHARS) {
      end = i - 1;
      break;
    }
    out.push(`${String(i).padStart(width)}│${text}`);
    chars += text.length + width + 2;
  }
  const head =
    `${label(doc)} (${doc.languageId}), lignes ${start} à ${end} sur ${total}` +
    (doc.isDirty ? ", modifications non enregistrées" : "") +
    (end < (endLine ?? total) ? ` — la suite : start_line=${end + 1}` : "");
  return `${head}\n${out.join("\n")}`;
}

export function diagnostics(doc: vscode.TextDocument): string {
  const severity = ["erreur", "avertissement", "information", "indice"];
  const found = vscode.languages
    .getDiagnostics(doc.uri)
    .slice()
    .sort((a, b) => a.severity - b.severity || a.range.start.line - b.range.start.line);
  if (!found.length) return `${label(doc)} : aucun problème signalé.`;
  const lines = found
    .slice(0, MAX_DIAGNOSTICS)
    .map(
      (d) =>
        `ligne ${d.range.start.line + 1}, ${severity[d.severity] ?? "?"} : ${d.message.replace(/\s+/g, " ")}` +
        (d.source ? ` (${d.source})` : ""),
    );
  const more = found.length > MAX_DIAGNOSTICS ? `\n… et ${found.length - MAX_DIAGNOSTICS} de plus` : "";
  return `${label(doc)} : ${found.length} problème(s)\n${lines.join("\n")}${more}`;
}

// --- edits proposed as a diff --------------------------------------------------------------------

export interface Replacement {
  old_text: string;
  new_text: string;
}

interface Edit {
  start: number;
  end: number;
  text: string;
}

interface Proposal {
  id: number;
  doc: vscode.TextDocument;
  version: number;
  original: string; // the file's text when proposed
  edits: Edit[]; // in the file's order: modification 1 is the first from the top
  spans: { first: number; last: number }[]; // the lines of the file each edit replaces (from 0)
  uri: vscode.Uri;
  stored: string; // the proposed text as last saved in the view (the user may change it there)
  mtime: number;
}

const proposals = new Map<number, Proposal>();
let nextId = 1;

function proposalOf(uri: vscode.Uri): Proposal | undefined {
  return uri.scheme === PROPOSAL_SCHEME ? proposals.get(Number(uri.path.split("/")[1])) : undefined;
}

/** The proposed texts, on the right of the diff: writable, so that the diff view offers its
 * margin arrow undoing one modification (and the user may touch the proposal up). */
export class ProposalFiles implements vscode.FileSystemProvider {
  private readonly emitter = new vscode.EventEmitter<vscode.FileChangeEvent[]>();
  readonly onDidChangeFile = this.emitter.event;

  watch(): vscode.Disposable {
    return new vscode.Disposable(() => undefined);
  }

  stat(uri: vscode.Uri): vscode.FileStat {
    const p = proposalOf(uri);
    if (!p) throw vscode.FileSystemError.FileNotFound(uri);
    return { type: vscode.FileType.File, ctime: p.mtime, mtime: p.mtime, size: Buffer.byteLength(p.stored) };
  }

  readFile(uri: vscode.Uri): Uint8Array {
    const p = proposalOf(uri);
    if (!p) throw vscode.FileSystemError.FileNotFound(uri);
    return Buffer.from(p.stored, "utf8");
  }

  writeFile(uri: vscode.Uri, content: Uint8Array): void {
    const p = proposalOf(uri);
    if (!p) return; // applied or discarded meanwhile: nothing to keep
    p.stored = Buffer.from(content).toString("utf8");
    p.mtime = Date.now();
    this.emitter.fire([{ type: vscode.FileChangeType.Changed, uri }]);
  }

  readDirectory(): [string, vscode.FileType][] {
    return [];
  }

  createDirectory(): void {
    throw vscode.FileSystemError.NoPermissions("proposition de l'assistant");
  }

  delete(): void {
    throw vscode.FileSystemError.NoPermissions("proposition de l'assistant");
  }

  rename(): void {
    throw vscode.FileSystemError.NoPermissions("proposition de l'assistant");
  }
}

/** The proposal's text as the view shows it, the user's changes included. */
function proposedText(p: Proposal): string {
  const open = vscode.workspace.textDocuments.find((d) => !d.isClosed && d.uri.toString() === p.uri.toString());
  return open ? open.getText() : p.stored;
}

// --- which modifications the view still shows ------------------------------------------------

export interface Hunk {
  a0: number; // lines a0..a1 (excluded) of the file…
  a1: number;
  b0: number; // …replaced by lines b0..b1 of the proposal
  b1: number;
  numbers: number[]; // the modifications it belongs to (none: the user's own touch)
}

const MAX_DIFF_CELLS = 4_000_000;

/** Lines with their ends: joined again, the text unchanged. */
export function splitLines(text: string): string[] {
  return text.match(/[^\n]*\n|[^\n]+$/g) ?? [];
}

/** The blocks of lines that differ between ``a`` and ``b`` (a longest common subsequence
 * between the lines left once the common start and end are set aside). */
export function diffLines(a: string[], b: string[]): Hunk[] {
  let pre = 0;
  while (pre < a.length && pre < b.length && a[pre] === b[pre]) pre++;
  let suf = 0;
  while (suf < a.length - pre && suf < b.length - pre && a[a.length - 1 - suf] === b[b.length - 1 - suf]) suf++;
  const n = a.length - pre - suf;
  const m = b.length - pre - suf;
  if (n === 0 && m === 0) return [];
  if (n === 0 || m === 0 || n * m > MAX_DIFF_CELLS) return [{ a0: pre, a1: pre + n, b0: pre, b1: pre + m, numbers: [] }];
  const w = m + 1;
  const common = new Int32Array((n + 1) * w); // common[i, j]: of a[pre+i..] and b[pre+j..]
  for (let i = n - 1; i >= 0; i--)
    for (let j = m - 1; j >= 0; j--)
      common[i * w + j] =
        a[pre + i] === b[pre + j] ? common[(i + 1) * w + j + 1] + 1 : Math.max(common[(i + 1) * w + j], common[i * w + j + 1]);
  const hunks: Hunk[] = [];
  let open: Hunk | undefined;
  let i = 0;
  let j = 0;
  while (i < n || j < m) {
    if (i < n && j < m && a[pre + i] === b[pre + j]) {
      if (open) hunks.push(open);
      open = undefined;
      i++;
      j++;
      continue;
    }
    open ??= { a0: pre + i, a1: pre + i, b0: pre + j, b1: pre + j, numbers: [] };
    if (i < n && (j >= m || common[(i + 1) * w + j] >= common[i * w + j + 1])) open.a1 = pre + ++i;
    else open.b1 = pre + ++j;
  }
  if (open) hunks.push(open);
  return hunks;
}

/** Each block numbered by the modifications whose lines it touches. */
export function numbered(hunks: Hunk[], spans: { first: number; last: number }[]): Hunk[] {
  for (const h of hunks) {
    const lo = h.a0;
    const hi = Math.max(h.a0, h.a1 - 1);
    const touches = (s: { first: number; last: number }, slack: number) =>
      h.a1 === h.a0 ? s.first <= h.a0 && h.a0 <= s.last + 1 : lo <= s.last + slack && hi + slack >= s.first;
    h.numbers = spans.flatMap((s, k) => (touches(s, 0) ? [k + 1] : []));
    if (!h.numbers.length) h.numbers = spans.flatMap((s, k) => (touches(s, 1) ? [k + 1] : []));
  }
  return hunks;
}

function hunksOf(p: Proposal, proposed: string): Hunk[] {
  return numbered(diffLines(splitLines(p.original), splitLines(proposed)), p.spans);
}

function listed(numbers: Iterable<number>): string {
  return [...new Set(numbers)].sort((x, y) => x - y).join(", ");
}

function plural(count: number, word: string): string {
  return count > 1 ? `${word}s` : word;
}

// The numbers shown on the right of the diff, a badge at the start of each modification.
let numberStyle: vscode.TextEditorDecorationType | undefined;
const saving = new Map<string, ReturnType<typeof setTimeout>>();

function decorate(editor: vscode.TextEditor): void {
  const p = proposalOf(editor.document.uri);
  if (!p || !numberStyle) return;
  const doc = editor.document;
  const marks = hunksOf(p, doc.getText())
    .filter((h) => h.numbers.length)
    .map((h) => {
      const line = Math.max(0, Math.min(h.b0, doc.lineCount - 1));
      const badge = ` ${listed(h.numbers)}${h.b0 === h.b1 ? " ✕" : ""} `;
      const hover = new vscode.MarkdownString(
        `${plural(h.numbers.length, "Modification")} ${listed(h.numbers)} de la proposition n° ${p.id}` +
          (h.b0 === h.b1 ? " (lignes supprimées juste au-dessus)" : "") +
          " : la flèche de la marge, entre les deux côtés, l'écarte.",
      );
      return { range: doc.lineAt(line).range, hoverMessage: hover, renderOptions: { before: { contentText: badge } } };
    });
  editor.setDecorations(numberStyle, marks);
}

/** The view's changes kept at once (no « save? » when the diff closes). */
function keep(doc: vscode.TextDocument): void {
  const key = doc.uri.toString();
  clearTimeout(saving.get(key));
  saving.set(
    key,
    setTimeout(() => {
      saving.delete(key);
      if (!doc.isClosed && doc.isDirty) void doc.save();
    }, 300),
  );
}

/** Whether a proposal's diff is in front: the view's buttons (« Appliquer », « Abandonner »). */
function showButtons(): void {
  void vscode.commands.executeCommand("setContext", "aivoicecontrol.proposalInFront", !!proposalInFront());
}

export function followProposals(context: vscode.ExtensionContext): void {
  numberStyle = vscode.window.createTextEditorDecorationType({
    before: {
      margin: "0 0.6em 0 0",
      color: new vscode.ThemeColor("badge.foreground"),
      backgroundColor: new vscode.ThemeColor("badge.background"),
      fontWeight: "bold",
    },
  });
  const all = () => vscode.window.visibleTextEditors.forEach(decorate);
  context.subscriptions.push(
    numberStyle,
    vscode.window.onDidChangeVisibleTextEditors(all),
    vscode.window.tabGroups.onDidChangeTabs(showButtons),
    vscode.window.tabGroups.onDidChangeTabGroups(showButtons),
    vscode.window.onDidChangeActiveTextEditor(showButtons),
    vscode.workspace.onDidChangeTextDocument((e) => {
      if (!proposalOf(e.document.uri)) return;
      vscode.window.visibleTextEditors.filter((ed) => ed.document === e.document).forEach(decorate);
      keep(e.document);
    }),
  );
}

function occurrences(text: string, part: string): number[] {
  const found: number[] = [];
  for (let at = text.indexOf(part); at >= 0; at = text.indexOf(part, at + 1)) found.push(at);
  return found;
}

/** Where each replacement goes; ``text`` the document's text. Raises when one is not found
 * exactly once, or two overlap. */
export function locate(text: string, replacements: Replacement[]): Edit[] {
  if (!replacements.length) throw new ToolError("Aucune modification donnée.");
  const eol = text.includes("\r\n") ? "\r\n" : "\n";
  const edits = replacements.map((r, i) => {
    const old = r.old_text.replace(/\r?\n/g, eol);
    if (!old) throw new ToolError(`Modification ${i + 1} : old_text est vide.`);
    const at = occurrences(text, old);
    if (at.length === 0)
      throw new ToolError(
        `Modification ${i + 1} : old_text introuvable tel quel (espaces et retraits compris) ; relire le passage avec editor_read.`,
      );
    if (at.length > 1)
      throw new ToolError(`Modification ${i + 1} : old_text se trouve ${at.length} fois ; l'allonger pour qu'il soit unique.`);
    return { start: at[0], end: at[0] + old.length, text: r.new_text.replace(/\r?\n/g, eol) };
  });
  edits.sort((a, b) => a.start - b.start);
  for (let i = 1; i < edits.length; i++)
    if (edits[i].start < edits[i - 1].end) throw new ToolError("Deux modifications se chevauchent : les réunir en une seule.");
  return edits;
}

export function applied(text: string, edits: Edit[]): string {
  let out = "";
  let at = 0;
  for (const e of edits) {
    out += text.slice(at, e.start) + e.text;
    at = e.end;
  }
  return out + text.slice(at);
}

function lineCounts(text: string, edits: Edit[]): [number, number] {
  let added = 0;
  let removed = 0;
  for (const e of edits) {
    const before = text.slice(e.start, e.end).split("\n").length;
    const after = e.text.split("\n").length;
    if (after > before) added += after - before;
    else removed += before - after;
  }
  return [added, removed];
}

function diffTabs(uri: vscode.Uri): vscode.Tab[] {
  return vscode.window.tabGroups.all
    .flatMap((g) => g.tabs)
    .filter((t) => t.input instanceof vscode.TabInputTextDiff && t.input.modified.toString() === uri.toString());
}

async function closeDiff(p: Proposal): Promise<void> {
  const open = vscode.workspace.textDocuments.find((d) => !d.isClosed && d.uri.toString() === p.uri.toString());
  if (open?.isDirty) await open.save();
  const tabs = diffTabs(p.uri);
  if (tabs.length) await vscode.window.tabGroups.close(tabs);
}

function lineOf(text: string, offset: number): number {
  let line = 0;
  for (let at = text.indexOf("\n"); at >= 0 && at < offset; at = text.indexOf("\n", at + 1)) line++;
  return line;
}

function where(span: { first: number; last: number }): string {
  return span.first === span.last ? `ligne ${span.first + 1}` : `lignes ${span.first + 1}-${span.last + 1}`;
}

export async function proposeEdit(replacements: Replacement[], file?: string): Promise<string> {
  const doc = await documentFor(file);
  const text = doc.getText();
  const edits = locate(text, replacements);
  for (const [id, old] of proposals)
    if (old.doc === doc) {
      await closeDiff(old); // one proposal per file: the new one replaces it
      proposals.delete(id);
    }
  const id = nextId++;
  const uri = vscode.Uri.from({ scheme: PROPOSAL_SCHEME, path: `/${id}/${path.basename(doc.fileName)}` });
  const spans = edits.map((e) => ({
    first: lineOf(text, e.start),
    last: lineOf(text, e.end > e.start ? e.end - 1 : e.start),
  }));
  const proposed = applied(text, edits);
  proposals.set(id, { id, doc, version: doc.version, original: text, edits, spans, uri, stored: proposed, mtime: Date.now() });
  const title = `${path.basename(doc.fileName)} ↔ proposition de l'assistant (n° ${id})`;
  await vscode.commands.executeCommand("vscode.diff", doc.uri, uri, title, { preview: false });
  showButtons();
  const [added, removed] = lineCounts(text, edits);
  const numbers = spans.map((s, k) => `${k + 1} : ${where(s)}`).join(" ; ");
  return (
    `Proposition n° ${id} montrée dans l'éditeur (vue de différences) : ${edits.length} ${plural(edits.length, "modification")} de ` +
    `${label(doc)}, +${added} −${removed} ligne(s), numérotées dans la vue de haut en bas (${numbers}). ` +
    `Rien n'est appliqué : terminer la demande en le disant à l'utilisateur. Il la regarde, peut y écarter lui-même ` +
    `une modification (flèche de la marge), puis dit « valide » (editor_apply_edit, dans sa demande suivante) ou ` +
    `« abandonne » (editor_discard_edit), ou clique le bouton de la vue.`
  );
}

async function dropped(p: Proposal, why: string): Promise<never> {
  proposals.delete(p.id);
  await closeDiff(p);
  throw new ToolError(why);
}

/** The proposal applied as the view shows it: what the user set aside there (margin arrow) left
 * out, their own touches kept. */
export async function applyEdit(proposal?: number): Promise<string> {
  const p = proposalMeant(proposal);
  const id = p.id;
  if (p.doc.isClosed) await dropped(p, `Le fichier de la proposition n° ${id} a été fermé : refaire la proposition.`);
  if (p.doc.version !== p.version)
    await dropped(p, `${label(p.doc)} a changé depuis la proposition n° ${id} : la relire et en refaire une.`);
  const count = p.edits.length;
  const proposed = proposedText(p);
  const kept = hunksOf(p, proposed);
  const done = new Set(kept.flatMap((h) => h.numbers));
  const own = kept.some((h) => !h.numbers.length);
  const setAside = p.edits.map((_, k) => k + 1).filter((n) => !done.has(n));
  const notes: string[] = [];
  if (setAside.length) notes.push(`écartée(s) par l'utilisateur dans la vue : ${listed(setAside)}`);
  if (!kept.length) {
    proposals.delete(id);
    await closeDiff(p);
    return `Rien appliqué : ${label(p.doc)} reste inchangé${notes.length ? ` (${notes.join(" ; ")})` : ""}.`;
  }
  const aLines = splitLines(p.original);
  const bLines = splitLines(proposed);
  const offsets = (lines: string[]) => lines.reduce((acc, l) => (acc.push(acc[acc.length - 1] + l.length), acc), [0]);
  const aAt = offsets(aLines);
  const bAt = offsets(bLines);
  const edit = new vscode.WorkspaceEdit();
  for (const h of kept)
    edit.replace(
      p.doc.uri,
      new vscode.Range(p.doc.positionAt(aAt[h.a0]), p.doc.positionAt(aAt[h.a1])),
      proposed.slice(bAt[h.b0], bAt[h.b1]),
    );
  const firstStart = aAt[kept[0].a0];
  if (!(await vscode.workspace.applyEdit(edit))) throw new ToolError("L'éditeur a refusé la modification.");
  proposals.delete(id);
  await closeDiff(p);
  const editor = await vscode.window.showTextDocument(p.doc, { preview: false, preserveFocus: false });
  const at = p.doc.positionAt(firstStart);
  editor.selection = new vscode.Selection(at, at);
  editor.revealRange(new vscode.Range(at, at), vscode.TextEditorRevealType.InCenterIfOutsideViewport);
  const which =
    done.size === count && !notes.length
      ? ""
      : ` : ${done.size ? `${plural(done.size, "modification")} ${listed(done)}` : "rien de la proposition"}` +
        (notes.length ? ` (${notes.join(" ; ")})` : "");
  return (
    `Proposition n° ${id} appliquée dans ${label(p.doc)}${which}${own ? ", avec les retouches de l'utilisateur" : ""}, ` +
    `pas enregistrée : l'utilisateur peut l'annuler avec Ctrl+Z, ou l'enregistrer avec Ctrl+S.`
  );
}

export async function discardEdit(proposal?: number): Promise<string> {
  if (proposal !== undefined && !proposals.has(proposal)) return `Pas de proposition n° ${proposal} en attente.`;
  const p = proposalMeant(proposal);
  proposals.delete(p.id);
  await closeDiff(p);
  return `Proposition n° ${p.id} abandonnée, ${label(p.doc)} inchangé.`;
}

// --- files ------------------------------------------------------------------------------------

export async function openFile(file: string, line?: number): Promise<string> {
  const wanted = expand(file);
  if (!path.isAbsolute(wanted) && !(vscode.workspace.workspaceFolders ?? []).length)
    throw new ToolError(`« ${file} » : donner le chemin complet (aucun dossier ouvert dans cette fenêtre).`);
  const target = path.isAbsolute(wanted) ? wanted : path.join(vscode.workspace.workspaceFolders![0].uri.fsPath, wanted);
  let doc: vscode.TextDocument;
  try {
    doc = await vscode.workspace.openTextDocument(vscode.Uri.file(target));
  } catch {
    throw new ToolError(`« ${shown(target)} » n'existe pas ou n'est pas un fichier texte.`);
  }
  const editor = await vscode.window.showTextDocument(doc, { preview: false });
  if (line && line >= 1) {
    const at = new vscode.Position(Math.min(line, doc.lineCount) - 1, 0);
    editor.selection = new vscode.Selection(at, at);
    editor.revealRange(new vscode.Range(at, at), vscode.TextEditorRevealType.InCenter);
  }
  return `${label(doc)} ouvert${line ? `, ligne ${Math.min(line, doc.lineCount)}` : ""} (${doc.lineCount} lignes).`;
}

export async function saveFile(file?: string): Promise<string> {
  const doc = await documentFor(file);
  if (!doc.isDirty) return `${label(doc)} : rien à enregistrer.`;
  if (doc.isUntitled) throw new ToolError("Fichier sans nom : l'utilisateur doit choisir où l'enregistrer (Ctrl+S).");
  if (!(await doc.save())) throw new ToolError(`${label(doc)} n'a pas été enregistré.`);
  return `${label(doc)} enregistré.`;
}

