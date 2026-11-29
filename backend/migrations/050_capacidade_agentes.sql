alter table public.console_agents
  add column max_simultaneous_consoles integer not null default 4
  check (max_simultaneous_consoles >= 1);

alter table public.consoles
  add column agent_capacity_released boolean not null default false;
