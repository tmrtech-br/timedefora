// Standalone k6 is intentionally disabled: environment flags cannot attest the
// effective listener, database, providers or a global request budget across VUs.
// Use run_load.py, whose preflight and independent ceilings are mandatory.
// No override/attestation format is accepted until a verified launcher exists.
throw new Error('[BLOQUEADO POR SEGURAN?A] k6 aut?nomo desabilitado; execute load/run_load.py com preflight e tetos de requests.');
export default function () {}
