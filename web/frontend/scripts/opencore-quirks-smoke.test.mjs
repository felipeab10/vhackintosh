import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import { dirname, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import test from 'node:test';

const root = resolve(dirname(fileURLToPath(import.meta.url)), '..');

test('OpencoreQuirksPanel implements required edit-mode UX', async () => {
  const panel = await readFile(resolve(root, 'src/OpencoreQuirksPanel.tsx'), 'utf8');
  const editor = await readFile(resolve(root, 'src/VmEditor.tsx'), 'utf8');
  const styles = await readFile(resolve(root, 'src/styles.css'), 'utf8');

  // VmEditor integration
  assert.match(editor, /OpencoreQuirksPanel/);
  assert.match(editor, /isEdit && vmId && <OpencoreQuirksPanel/);
  assert.match(editor, /Gerencie os quirks do OpenCore na seção abaixo; a alteração regenera a EFI e vale no próximo boot\./);

  // Grouping and key UX
  for (const section of ['ACPI', 'Booter', 'Kernel']) assert.match(panel, new RegExp(section));
  assert.match(panel, /Buscar quirk por nome/);
  assert.match(panel, /alterado/);
  assert.match(panel, /Reverter para gerado/);
  assert.match(panel, /efetivo/);
  assert.match(panel, /desired/);
  assert.match(panel, /Há quirks salvos que a EFI atual ainda não reflete/);

  // Disabled/edit gating and confirmation
  assert.match(panel, /A VM precisa estar desligada para aplicar quirks do OpenCore\./);
  assert.match(panel, /Aplicar quirks do OpenCore\?/);
  assert.match(panel, /A EFI será regenerada\. A VM deve estar desligada; ela não é reiniciada e a alteração vale no próximo boot\./);
  assert.match(panel, /Digite \{id\} para confirmar/);

  // API wiring
  assert.match(panel, /\/opencore\/quirks\/state/);
  assert.match(panel, /\/opencore\/quirks/);
  assert.match(panel, /If-Match/);

  // Basic style hooks
  assert.match(styles, /\.vm-quirks-row/);
  assert.match(styles, /\.vm-quirks-badge/);
});
