export type ConsoleNowState = 'livre' | 'sessao' | 'preparando' | 'limpeza' | 'manutencao' | 'offline' | 'desativado';
export type ConsoleNowFilter = ConsoleNowState | 'todos' | 'falha_aberta';

export type ConsoleNowFilterable = {
  state: ConsoleNowState;
  name?: string;
  code?: string;
  platform?: string;
  agent_name?: string | null;
  owner_name?: string | null;
  session?: { game?: string } | null;
  failure?: { open: boolean; code?: string; what?: string } | null;
};

export declare const CONSOLE_NOW_FILTERS: ReadonlyArray<{ key: ConsoleNowFilter; label: string }>;

export declare function hasOpenFailure(card: { failure?: { open?: boolean } | null } | null | undefined): boolean;
export declare function matchesConsoleNowSearch(card: ConsoleNowFilterable, query?: string): boolean;
export declare function matchesConsoleNowFilter(card: ConsoleNowFilterable, filter: ConsoleNowFilter): boolean;
export declare function filterConsoleNow<T extends ConsoleNowFilterable>(consoles: T[], filter: ConsoleNowFilter, query?: string): T[];
export declare function countConsoleNowFilters(consoles: ConsoleNowFilterable[], query?: string): Record<ConsoleNowFilter, number>;
