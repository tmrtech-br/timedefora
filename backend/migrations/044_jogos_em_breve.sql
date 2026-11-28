-- 044 - Jogos "Em breve": aparecem no catálogo (imagem em tons de cinza e selo) sem permitir reserva.
alter table public.games add column if not exists is_coming_soon boolean not null default false;
