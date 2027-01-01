export function recommendedAgents(agents: { id: string; worst_free: number | null; max_simultaneous_consoles: number; linked_consoles: number }[]) {
  const hours = Math.max(0, ...agents.map(agent => agent.worst_free ?? 0));
  const consoles = Math.max(0, ...agents.map(agent => agent.max_simultaneous_consoles - agent.linked_consoles));
  return agents.map(agent => ({
    id: agent.id,
    bestHours: hours > 0 && agent.worst_free === hours,
    mostConsoleSpace: consoles > 0 && agent.max_simultaneous_consoles - agent.linked_consoles === consoles,
  }));
}
