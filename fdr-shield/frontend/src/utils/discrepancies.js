const FIELD_LABELS = {
  fdr_number: 'FDR number',
  bank_name: 'Bank',
  branch: 'Branch',
  holder: 'Holder',
  holder_name: 'Holder',
  amount: 'Amount',
  issue_date: 'Issue date',
  maturity_date: 'Maturity date',
};

const SOURCE_LABELS = {
  ocr: 'Document scan',
  validation_rule: 'Validation rule',
  bank_api: 'Bank gateway',
};

export function fieldLabel(field) {
  if (!field) return 'Document field';
  return FIELD_LABELS[field] || String(field).replaceAll('_', ' ');
}

export function sourceLabel(source) {
  if (!source) return 'Review check';
  return SOURCE_LABELS[source] || String(source).replaceAll('_', ' ');
}

export function isRegistryDuplicate(item) {
  return item?.rule_id === 'duplicate_instrument_reference';
}

export function severityLabel(severity) {
  if (severity === 'high') return 'High priority';
  if (severity === 'medium') return 'Review priority';
  return 'Low priority';
}

export function observationSummary(item) {
  if (isRegistryDuplicate(item)) {
    return `This FDR number already exists in the registry. Registry duplicate check only — this is not a document scan mismatch.`;
  }
  const declared = item?.declared_value || '—';
  const found = item?.extracted_value;
  if (found == null || found === '') {
    return `Declared: ${declared} · Not confidently read from the document`;
  }
  return `Declared: ${declared} · Found: ${found}`;
}
