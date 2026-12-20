/** Preserva somente sinalizadores de diagnóstico explicitamente habilitados. */
export function withDiagnosticQuery(path: string, search: string): string {
  const source = new URLSearchParams(search);
  const allowed = new URLSearchParams();
  for (const key of ['diag', 'diagvideo']) {
    if (source.get(key) === '1') allowed.set(key, '1');
  }
  const query = allowed.toString();
  return query ? `${path}?${query}` : path;
}
