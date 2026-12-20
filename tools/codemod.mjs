// One-off migration helper: converts the Next.js/Tailwind web components to React Native primitives.
// Usage: node tools/codemod.mjs <in.tsx> <out.tsx>
import fs from "node:fs";
import ts from "typescript";

const [, , inFile, outFile] = process.argv;
const src = fs.readFileSync(inFile, "utf8");
const sf = ts.createSourceFile(inFile, src, ts.ScriptTarget.Latest, true, ts.ScriptKind.TSX);

const VIEW = new Set(["div", "section", "aside", "main", "nav", "header", "footer", "form", "ul", "ol", "li", "article", "fieldset", "details", "summary", "dl", "dd", "dt"]);
const TEXT = new Set(["span", "p", "h1", "h2", "h3", "h4", "h5", "h6", "label", "strong", "em", "b", "i", "small", "code", "kbd", "pre", "a", "time", "sup", "sub", "mark"]);
const DROP_ATTRS = new Set(["title", "type", "required", "htmlFor", "rel", "target", "role", "tabIndex", "spellCheck", "aria-hidden", "aria-label", "aria-live", "aria-pressed", "aria-expanded", "autoComplete", "name", "id", "min", "max", "step", "accept", "href", "inputMode", "onSubmit"]);
const used = new Set();
const edits = [];

function tagName(node) { return node.tagName.getText(sf); }
function classNameOf(attrs) {
  for (const a of attrs.properties) if (ts.isJsxAttribute(a) && a.name.getText(sf) === "className") return a.initializer ? a.initializer.getText(sf) : "";
  return "";
}
const BOX = /(^|[\s"'`{])(?:(?:[a-z0-9-]+:)*)(flex|inline-flex|grid|block|inline-block|bg-|border|rounded|p[xytblr]?-\d|w-\d|h-\d|min-w-|min-h-|gap-|shrink-0|absolute|relative)/;
function mapTag(name, attrs) {
  const cls = classNameOf(attrs);
  if (name === "label") return "View";
  if (TEXT.has(name) && name === "span" && BOX.test(cls)) return "View";
  if (VIEW.has(name) && /\bonClick\b/.test(attrs.getText(sf))) return "Pressable";
  if (VIEW.has(name)) {
    if (/overflow-(y-)?(auto|scroll)/.test(cls) && !/overflow-x-auto/.test(cls)) return "ScrollView";
    if (/overflow-x-(auto|scroll)/.test(cls)) return "ScrollView";
    return "View";
  }
  if (TEXT.has(name)) return "Text";
  switch (name) {
    case "button": return "Pressable";
    case "input": {
      const t = attrs.getText(sf);
      if (/type="checkbox"/.test(t)) return "Checkbox";
      if (/type="(datetime-local|date|time)"/.test(t)) return "DateTimeInput";
      return "TextInput";
    }
    case "textarea": return "TextInput";
    case "select": return "Select";
    case "option": return "SelectOption";
    default: return null;
  }
}
function replaceNode(node, text) { edits.push([node.getStart(sf), node.getEnd(), text]); }

// Pre-compute which opening elements map to what so closing tags stay consistent.
const submitHandlers = new Map(); // button open node -> handler text
function collectForm(node) {
  if (!ts.isJsxElement(node) || tagName(node.openingElement) !== "form") return;
  let handler = null;
  for (const a of node.openingElement.attributes.properties) {
    if (ts.isJsxAttribute(a) && a.name.getText(sf) === "onSubmit" && a.initializer && ts.isJsxExpression(a.initializer) && a.initializer.expression) {
      handler = a.initializer.expression.getText(sf);
    }
  }
  if (!handler || !/^[A-Za-z_$][\w$]*$/.test(handler)) { if (handler) console.warn("  form handler is not an identifier:", handler.slice(0, 60)); return; }
  const walk = (n) => {
    const open = ts.isJsxElement(n) ? n.openingElement : ts.isJsxSelfClosingElement(n) ? n : null;
    if (open && tagName(open) === "button") {
      const t = open.attributes.getText(sf);
      if (!/onClick/.test(t) && !/type="button"/.test(t)) submitHandlers.set(open, handler);
    }
    ts.forEachChild(n, walk);
  };
  ts.forEachChild(node, walk);
}
function visit(node) {
  collectForm(node);
  if (ts.isJsxElement(node)) {
    const open = node.openingElement;
    const name = tagName(open);
    const mapped = mapTag(name, open.attributes);
    if (mapped) {
      used.add(mapped);
      replaceNode(open.tagName, mapped);
      replaceNode(node.closingElement.tagName, mapped);
      fixAttrs(open.attributes, name, mapped);
      if (mapped === "ScrollView" && /overflow-x-(auto|scroll)/.test(classNameOf(open.attributes))) {
        edits.push([open.tagName.getEnd(), open.tagName.getEnd(), " horizontal"]);
      }
    }
  } else if (ts.isJsxSelfClosingElement(node)) {
    const name = tagName(node);
    const mapped = mapTag(name, node.attributes);
    if (mapped) {
      used.add(mapped);
      replaceNode(node.tagName, mapped);
      fixAttrs(node.attributes, name, mapped);
    }
  }
  ts.forEachChild(node, visit);
}

function fixAttrs(attrs, original, mapped) {
  const owner = attrs.parent;
  if (submitHandlers.has(owner)) edits.push([attrs.getStart(sf), attrs.getStart(sf), ` onPress={() => void ${submitHandlers.get(owner)}()} `]);
  if (mapped === "DateTimeInput") {
    const m = attrs.getText(sf).match(/type="(datetime-local|date|time)"/);
    edits.push([owner.tagName.getEnd(), owner.tagName.getEnd(), ` kind="${m[1]}"`]);
  }
  if (original === "input" && /type="number"/.test(attrs.getText(sf))) edits.push([owner.tagName.getEnd(), owner.tagName.getEnd(), ` keyboardType="numeric"`]);
  for (const a of attrs.properties) {
    if (!ts.isJsxAttribute(a)) continue;
    const n = a.name.getText(sf);
    const init = a.initializer ? a.initializer.getText(sf) : "";
    if (n === "onKeyDown" && mapped === "Pressable") edits.push([a.getFullStart(), a.getEnd(), ""]);
    else if (n === "onClick") replaceNode(a.name, "onPress");
    else if (n === "onChange" && (mapped === "TextInput")) {
      replaceNode(a.name, "onChangeText");
      if (a.initializer && ts.isJsxExpression(a.initializer) && a.initializer.expression) {
        const fn = a.initializer.expression;
        if (ts.isArrowFunction(fn) && fn.parameters.length === 1) {
          const p = fn.parameters[0].name.getText(sf);
          let body = fn.body.getText(sf).replace(new RegExp(`${p}\\.target\\.value`, "g"), "v");
          edits.push([fn.getStart(sf), fn.getEnd(), `(v: string) => ${body}`]);
        }
      }
    } else if (n === "onChange" && mapped === "Select") {
      replaceNode(a.name, "onValueChange");
      if (a.initializer && ts.isJsxExpression(a.initializer) && a.initializer.expression) {
        const fn = a.initializer.expression;
        if (ts.isArrowFunction(fn) && fn.parameters.length === 1) {
          const p = fn.parameters[0].name.getText(sf);
          let body = fn.body.getText(sf).replace(new RegExp(`${p}\\.target\\.value`, "g"), "v");
          edits.push([fn.getStart(sf), fn.getEnd(), `(v: string) => ${body}`]);
        }
      }
    } else if (n === "onChange" && mapped === "Checkbox") {
      if (a.initializer && ts.isJsxExpression(a.initializer) && a.initializer.expression) {
        const fn = a.initializer.expression;
        if (ts.isArrowFunction(fn) && fn.parameters.length === 1) {
          const p = fn.parameters[0].name.getText(sf);
          let body = fn.body.getText(sf).replace(new RegExp(`${p}\\.target\\.checked`, "g"), "v");
          edits.push([fn.getStart(sf), fn.getEnd(), `(v: boolean) => ${body}`]);
        }
      }
    } else if (n === "rows" && original === "textarea") {
      // keep `rows` for the TextInput shim, add multiline
    } else if (DROP_ATTRS.has(n) || n.startsWith("aria-") || n.startsWith("data-")) {
      // drop attribute (include leading whitespace)
      edits.push([a.getFullStart(), a.getEnd(), ""]);
    }
    if (mapped === "DateTimeInput" && n === "onChange" && a.initializer && ts.isJsxExpression(a.initializer) && a.initializer.expression) {
      replaceNode(a.name, "onChangeValue");
      const fn = a.initializer.expression;
      if (ts.isArrowFunction(fn) && fn.parameters.length === 1) {
        const p = fn.parameters[0].name.getText(sf);
        edits.push([fn.getStart(sf), fn.getEnd(), `(v: string) => ${fn.body.getText(sf).replace(new RegExp(`${p}\\.target\\.value`, "g"), "v")}`]);
      }
    }
    if (n === "disabled" && mapped === "TextInput") { /* handled by shim */ }
  }
  if (original === "textarea") {
    const open = attrs.parent;
    edits.push([open.tagName.getEnd(), open.tagName.getEnd(), " multiline"]);
  }
}

visit(sf);

// apply edits back-to-front, dropping overlaps
edits.sort((a, b) => b[0] - a[0] || b[1] - a[1]);
let out = src;
let lastStart = Infinity;
for (const [s, e, t] of edits) {
  if (e > lastStart) continue;
  out = out.slice(0, s) + t + out.slice(e);
  lastStart = s;
}

// Module-level rewrites
out = out.replace(/\(e: React\.FormEvent\)/g, "(e?: unknown)").replace(/\n\s*e\.preventDefault\(\);/g, "");
out = out.replace(/^"use client";\n+/m, "");
out = out.replace(/from "lucide-react"/g, 'from "../ui/icons"');
out = out.replace(/from "@\/lib\/api"/g, 'from "@pacteus/api"');
out = out.replace(/from "\.\/types"/g, 'from "@pacteus/api"');
const ui = [...used].filter((n) => n !== "SelectOption").concat(used.has("SelectOption") ? ["SelectOption"] : []);
const header = `import { ${[...new Set(ui)].sort().join(", ")} } from "../ui";\n`;
const firstImportEnd = out.indexOf("\n", out.lastIndexOf("\nimport ") + 1);
out = out.replace(/(import React[^\n]*\n)/, `$1${header}`);
fs.writeFileSync(outFile, out);
console.log(`${inFile} -> ${outFile}: ${edits.length} edits, uses ${[...used].join(",")}`);
