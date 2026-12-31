export declare function payoutAt(iso: string): string;

export declare function retainedNotice(data: unknown, short: boolean):
  { kind: 'warn' | 'error' | 'info' | 'ok'; title: string; text: string } | null;
