# -*- coding: utf-8 -*-
from pathlib import Path
s = Path(__file__).resolve().parents[1] / 'modules' / 'm06_payment' / 'fill_payment_ego.py'
t = s.read_text(encoding='utf-8')
assert 'saveAndWait' in t, 'no save-draft api'
assert 'SystemExit(5)' in t, 'no payee gate'
print('save-draft-only + payee-gate OK')
