/** 核对手机样式改造没有改变分成计算、请求构造或其他已发布前端文件。 */
import assert from 'node:assert/strict';
import { createHash } from 'node:crypto';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';

const project = path.dirname(path.dirname(fileURLToPath(import.meta.url)));
const root = path.join(project, 'outputs/settlement-mobile-20260915');
const local = JSON.parse(fs.readFileSync(path.join(root, 'validation-path.json'), 'utf8')).path;
const ts = (await import(pathToFileURL(path.join(local, 'node_modules/typescript/lib/typescript.js')))).default;
const before = fs.readFileSync(path.join(root, 'baseline/frontend/components/SettlementCenter.tsx'), 'utf8');
const after = fs.readFileSync(path.join(root, 'candidate/frontend/components/SettlementCenter.tsx'), 'utf8');
const printer = ts.createPrinter({ removeComments: true });
const names = [
  'decimalToScaledInteger', 'yuanInputToCents', 'percentInputToBps', 'settlementPeriodForAccount',
  'calculateSettlementOwnerShareCents', 'allocateSettlementTransferOldestFirst', 'buildQuickInput',
  'quickEditComplete', 'quickTrialOwnerShare', 'summarizeSettlementOverview', 'billPreviewInput',
];

function functions(text) {
  const source = ts.createSourceFile('SettlementCenter.tsx', text, ts.ScriptTarget.Latest, true, ts.ScriptKind.TSX);
  const found = {};
  const visit = (node) => {
    if (ts.isVariableDeclaration(node) && names.includes(node.name.getText(source))) {
      found[node.name.getText(source)] = printer.printNode(ts.EmitHint.Unspecified, node, source);
    }
    ts.forEachChild(node, visit);
  };
  visit(source);
  return found;
}

const oldFunctions = functions(before);
const newFunctions = functions(after);
const checks = Object.fromEntries(names.map((name) => [name, Boolean(oldFunctions[name]) && oldFunctions[name] === newFunctions[name]]));
assert.ok(Object.values(checks).every(Boolean), JSON.stringify(checks));
const baseline = JSON.parse(fs.readFileSync(path.join(root, 'baseline.json'), 'utf8'));
const delta = JSON.parse(fs.readFileSync(path.join(root, 'source-delta.json'), 'utf8'));
const untouched = {};
const hash = (bytes) => createHash('sha256').update(bytes).digest('hex');
for (const [name, expected] of Object.entries(baseline.source_hashes)) {
  if (!(name in delta)) {
    untouched[name] = hash(fs.readFileSync(path.join(root, 'candidate/frontend', name))) === expected;
  }
}
assert.ok(Object.values(untouched).every(Boolean), '候选混入任务外改动');
assert.equal(fs.readFileSync(path.join(root, 'candidate/frontend/index.html'), 'utf8'), fs.readFileSync(path.join(root, 'baseline/frontend/index.html'), 'utf8'));
const result = { status: 'PASS', financial_functions_unchanged: checks, unrelated_source_files: Object.keys(untouched).length, unrelated_sources_unchanged: untouched, viewport_meta_unchanged: true };
fs.writeFileSync(path.join(root, 'source-audit.json'), JSON.stringify(result, null, 2) + '\n');
console.log(JSON.stringify({ status: result.status, financial_functions: names.length, unrelated_source_files: result.unrelated_source_files, viewport_meta_unchanged: true }));
