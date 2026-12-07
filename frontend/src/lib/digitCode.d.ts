export function onlyDigits(raw: string): string;
export function toSlots(value: string, length: number): string[];
export function fromSlots(slots: string[]): string;
export function applyInputChange(
  slots: string[],
  index: number,
  rawInput: string,
): { slots: string[]; focusIndex: number };
export function applyPaste(
  slots: string[],
  index: number,
  rawText: string,
): { slots: string[]; focusIndex: number; accepted: boolean };
export function applyBackspace(
  slots: string[],
  index: number,
): { slots: string[]; focusIndex: number };
