import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { createRequire } from "node:module";
import test from "node:test";
import { runInThisContext } from "node:vm";

const appRequire = createRequire(new URL("../package.json", import.meta.url));
const ts = appRequire("typescript");
const { createElement } = appRequire("react");
const { renderToStaticMarkup } = appRequire("react-dom/server");
const filename = new URL("../components/Chat.tsx", import.meta.url);
const compiled = ts.transpileModule(readFileSync(filename, "utf8"), {
  fileName: filename.pathname,
  compilerOptions: {
    target: ts.ScriptTarget.ES2022,
    module: ts.ModuleKind.CommonJS,
    jsx: ts.JsxEmit.ReactJSX,
    esModuleInterop: true,
  },
  reportDiagnostics: true,
});
const errors = compiled.diagnostics?.filter((d: any) => d.category === ts.DiagnosticCategory.Error) ?? [];
assert.deepEqual(errors.map((d: any) => ts.flattenDiagnosticMessageText(d.messageText, "\n")), []);
const loaded = { exports: {} as any };
const requireModule = (name: string) => name === "./Chat.module.css" ? {} : appRequire(name);
runInThisContext(`(function(module, exports, require) {\n${compiled.outputText}\n})`, {
  filename: filename.pathname,
})(loaded, loaded.exports, requireModule);

test("long chatbot disclosures are collapsed while explicit transmission consent stays visible", () => {
  const html = renderToStaticMarkup(createElement(loaded.exports.Chat));
  const details = html.match(/<details\b[^>]*>[\s\S]*?<\/details>/)?.[0];
  assert.ok(details, "Detailed service and privacy disclosure remains accessible");
  assert.doesNotMatch(details.split(">")[0], /\bopen\b/);
  assert.match(details, /이용 안내 · 개인정보/);
  assert.match(details, /Gemini 무료 API/);
  assert.match(details, /제품 개선에 사용될 수/);
  const outside = html.replace(details, "");
  assert.doesNotMatch(outside, /Gemini 무료 API|내부의 출처 있는 작가 소개|최대 250자/);
  assert.match(outside, /질문·대화·참고자료의 Google Gemini 전송 및 필요한 네이버 검색어 전송에 동의합니다/);
  assert.match(outside, /<input[^>]*type="checkbox"/);
  assert.doesNotMatch(outside.match(/<input[^>]*type="checkbox"[^>]*>/)?.[0] ?? "", /\bchecked\b/);
  assert.match(outside, /<button[^>]*type="submit"[^>]*disabled=""[^>]*>보내기/);
});
