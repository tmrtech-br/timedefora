-- 045 - Vitrine "Em breve": 7 jogos publicados como em breve (sem venda), com capa e banner próprios em /catalogo.
-- Idempotente: não altera jogos que já existam com o mesmo slug. Slug dos gêneros igual ao do painel (admin._set_game_relations).
with data(slug, title, short_description, description, age_rating, release_date, platform, genres, requirements) as (
  values
  ('ea-sports-fc-26', 'EA Sports FC 26', 'O futebol mais real, agora no seu navegador.',
   'Entre em campo com os maiores clubes, seleções e craques do planeta. Jogabilidade refinada, modos Carreira, Ultimate Team e Clubes, e partidas de tirar o fôlego jogadas em um PlayStation 5 de verdade, direto do seu navegador.',
   'L', date '2025-09-26', 'PS5', array['Esporte', 'Futebol'], 'Conexão estável (recomendado 25 Mbps ou mais) e controle compatível.'),
  ('nba-2k27', 'NBA 2K27', 'Domine a quadra e entre para a história.',
   'A experiência de basquete mais completa: MyCAREER, MyTEAM, A Cidade e os times da NBA com gráficos de última geração. Monte seu legado jogando em um PlayStation 5 pela nuvem.',
   'L', date '2026-09-04', 'PS5', array['Esporte', 'Basquete'], 'Conexão estável (recomendado 25 Mbps ou mais) e controle compatível.'),
  ('marvels-spider-man-2', 'Marvel''s Spider-Man 2', 'Dois heróis. Uma Nova York inteira.',
   'Peter Parker e Miles Morales unem forças contra Kraven e a ameaça do simbionte Venom. Balance-se por uma Nova York ainda maior, alterne entre os dois Homens-Aranha e viva uma aventura cinematográfica no PlayStation 5.',
   '12', date '2023-10-20', 'PS5', array['Ação', 'Aventura', 'Mundo Aberto'], 'Conexão estável (recomendado 25 Mbps ou mais) e controle compatível.'),
  ('gta-vi', 'GTA VI', 'Bem-vindo a Leonida. Tudo pode acontecer.',
   'Jason e Lucia sabem que as coisas não vão bem desde o início. Explore o estado de Leonida, inspirado na Flórida, no maior e mais detalhado mundo aberto já criado pela Rockstar Games.',
   '18', null, 'PS5', array['Ação', 'Mundo Aberto'], 'Conexão estável (recomendado 25 Mbps ou mais) e controle compatível.'),
  ('red-dead-redemption', 'Red Dead Redemption', 'O Velho Oeste espera por você.',
   'Viva a jornada de John Marston em uma fronteira americana brutal e implacável. Caçadas, duelos, cavalgadas e uma das histórias mais marcantes dos games, no PlayStation 4.',
   '18', date '2023-08-17', 'PS4', array['Ação', 'Aventura', 'Mundo Aberto'], 'Conexão estável (recomendado 25 Mbps ou mais) e controle compatível.'),
  ('uncharted-the-nathan-drake-collection', 'Uncharted: The Nathan Drake Collection', 'A grande aventura de Nathan Drake.',
   'Três aventuras em uma coleção: O Tesouro de Drake, Entre Ladrões e Drake''s Deception, remasterizados para o PlayStation 4. Tesouros perdidos, cidades esquecidas e ação cinematográfica.',
   '14', date '2015-10-07', 'PS4', array['Ação', 'Aventura'], 'Conexão estável (recomendado 25 Mbps ou mais) e controle compatível.'),
  ('hogwarts-legacy', 'Hogwarts Legacy', 'Viva a magia em Hogwarts no século XIX.',
   'Seja um estudante de Hogwarts nos anos 1800, aprenda feitiços, prepare poções, domestique criaturas mágicas e descubra um segredo antigo que pode mudar o mundo bruxo, no PlayStation 4.',
   '12', date '2023-05-05', 'PS4', array['Aventura', 'RPG', 'Mundo Aberto'], 'Conexão estável (recomendado 25 Mbps ou mais) e controle compatível.')
),
inserted as (
  insert into public.games (slug, title, short_description, description, cover_url, banner_url, age_rating, release_date, requirements,
                            status, is_coming_soon, min_minutes, max_minutes)
  select slug, title, short_description, description, '/catalogo/' || slug || '-capa.webp', '/catalogo/' || slug || '-banner.webp',
         age_rating, release_date, requirements, 'published', true, 10, 120
  from data
  on conflict (slug) do nothing
  returning id, slug
),
plat as (
  insert into public.game_platforms (game_id, platform_id)
  select i.id, p.id from inserted i join data d on d.slug = i.slug join public.platforms p on p.code = d.platform
  on conflict do nothing
  returning game_id
),
gen as (
  insert into public.genres (slug, name)
  select distinct trim(both '-' from regexp_replace(lower(g), '[^a-z0-9]+', '-', 'g')), g
  from data, unnest(genres) g
  on conflict (slug) do update set name = public.genres.name
  returning id, name
)
insert into public.game_genres (game_id, genre_id)
select i.id, coalesce(gn.id, ge.id)
from inserted i join data d on d.slug = i.slug
cross join unnest(d.genres) g
left join gen gn on gn.name = g
left join public.genres ge on ge.slug = trim(both '-' from regexp_replace(lower(g), '[^a-z0-9]+', '-', 'g'))
on conflict do nothing;
