// Connects Microsoft's Monaco editor to Streamlit. Everything is served by the app itself.
import * as monaco from "monaco-editor/editor/editor.api.js";
import "monaco-editor/languages/definitions/python/register.js";
import "./node_modules/monaco-editor/esm/vs/base/browser/ui/codicons/codicon/codicon.css";
import "./node_modules/monaco-editor/esm/vs/base/browser/ui/codicons/codicon/codicon-modifiers.css";
import "monaco-editor/editor/common/standaloneStrings.js";
import "monaco-editor/editor/browser/coreCommands.js";
import "monaco-editor/features/find/register.js";
import "monaco-editor/editor/contrib/bracketMatching/browser/bracketMatching.js";
import "monaco-editor/editor/contrib/caretOperations/browser/caretOperations.js";
import "monaco-editor/editor/contrib/clipboard/browser/clipboard.js";
import "monaco-editor/editor/contrib/comment/browser/comment.js";
import "monaco-editor/editor/contrib/contextmenu/browser/contextmenu.js";
import "monaco-editor/editor/contrib/cursorUndo/browser/cursorUndo.js";
import "monaco-editor/editor/contrib/folding/browser/folding.js";
import "monaco-editor/editor/contrib/hover/browser/hoverContribution.js";
import "monaco-editor/editor/contrib/indentation/browser/indentation.js";
import "monaco-editor/editor/contrib/linesOperations/browser/linesOperations.js";
import "monaco-editor/editor/contrib/multicursor/browser/multicursor.js";
import "monaco-editor/editor/contrib/smartSelect/browser/smartSelect.js";
import "monaco-editor/editor/contrib/snippet/browser/snippetController2.js";
import "monaco-editor/editor/contrib/suggest/browser/suggestController.js";
import "monaco-editor/editor/contrib/toggleTabFocusMode/browser/toggleTabFocusMode.js";
import "monaco-editor/editor/contrib/tokenization/browser/tokenization.js";
import "monaco-editor/editor/contrib/wordHighlighter/browser/wordHighlighter.js";
import "monaco-editor/editor/contrib/wordOperations/browser/wordOperations.js";
import "./main.css";

self.MonacoEnvironment = { getWorker: () => new Worker("editor.worker.js") };

const send = (type, data) =>
  window.parent.postMessage({ isStreamlitMessage: true, type: `streamlit:${type}`, ...data }, "*");

let editor;
let tables = {};
let timer;
let lastSent;

function sendCode() {
  clearTimeout(timer);
  const code = editor.getValue();
  if (code !== lastSent) {
    lastSent = code;
    send("setComponentValue", { value: code, dataType: "json" });
  }
}

function createEditor(args) {
  editor = monaco.editor.create(document.getElementById("editor"), {
    value: args.value,
    language: "python",
    automaticLayout: true,
    minimap: { enabled: false },
    scrollBeyondLastLine: false,
    fontSize: 14,
    tabSize: 4,
    fixedOverflowWidgets: true,
    quickSuggestions: { other: true, comments: false, strings: true },
    ariaLabel: "Formula code editor. Press Control M to move out with the Tab key.",
  });
  editor.getModel().setEOL(monaco.editor.EndOfLineSequence.LF);
  lastSent = args.value;
  editor.onDidChangeModelContent(() => {
    clearTimeout(timer);
    timer = setTimeout(sendCode, 400);
  });
  editor.onDidBlurEditorText(sendCode); // so a click on "Test" always uses the latest code
}

// Suggest table names after tables[ and column names after any other [
monaco.languages.registerCompletionItemProvider("python", {
  triggerCharacters: ['"', "'", "["],
  provideCompletionItems(model, position) {
    const word = model.getWordUntilPosition(position);
    const before = model.getLineContent(position.lineNumber).slice(0, word.startColumn - 1);
    const quoted = /["']$/.test(before);
    if (!quoted && !before.endsWith("[")) return { suggestions: [] };
    const range = new monaco.Range(
      position.lineNumber, word.startColumn, position.lineNumber, word.endColumn);
    const item = (name, detail, kind) => ({
      label: name, detail, kind, range, insertText: quoted ? name : `"${name}"`, filterText: quoted ? name : `"${name}"`,
    });
    if (/\btables\[["']?$/.test(before)) {
      return { suggestions: Object.keys(tables).map((t) =>
        item(t, "table", monaco.languages.CompletionItemKind.Struct)) };
    }
    const owners = {};
    for (const [table, columns] of Object.entries(tables)) {
      for (const column of columns) (owners[column] ||= []).push(table);
    }
    return { suggestions: Object.entries(owners).map(([column, from]) =>
      item(column, from.join(", "), monaco.languages.CompletionItemKind.Field)) };
  },
});

function showProblem(problem) {
  const model = editor.getModel();
  const markers = [];
  if (problem) {
    const line = Math.min(Math.max(problem.line || 1, 1), model.getLineCount());
    markers.push({
      severity: monaco.MarkerSeverity.Error,
      message: problem.message,
      startLineNumber: line,
      endLineNumber: line,
      startColumn: model.getLineFirstNonWhitespaceColumn(line) || 1,
      endColumn: model.getLineMaxColumn(line),
    });
  }
  monaco.editor.setModelMarkers(model, "formula", markers);
}

window.addEventListener("message", (event) => {
  if (event.source !== window.parent || event.data?.type !== "streamlit:render") return;
  const { args, theme } = event.data;
  tables = args.tables || {};
  monaco.editor.setTheme(theme?.base === "dark" ? "vs-dark" : "vs");
  if (!editor) {
    document.getElementById("editor").style.height = `${args.height}px`;
    createEditor(args);
    send("setFrameHeight", { height: args.height + 2 });
  }
  showProblem(args.problem);
});

send("componentReady", { apiVersion: 1 });
