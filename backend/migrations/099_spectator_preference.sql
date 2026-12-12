set local lock_timeout = '3s';
-- MEL-0133: owner decision 12/12/2026. Preferences only, no media recording.
-- Additive migration; do NOT apply in production without owner authorization.
alter table reservations add column spectator_broadcast_allowed boolean not null default true;
alter table game_sessions add column spectator_broadcast_allowed boolean not null default true;
