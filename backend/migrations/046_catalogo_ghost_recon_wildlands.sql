-- Atualiza a vitrine somente para o jogo identificado no console como Wildlands.
update public.games g
set title = 'Tom Clancy''s Ghost Recon Wildlands',
    short_description = 'Comande um esquadrão de elite em uma Bolívia de mundo aberto.',
    description = 'Lidere os Ghosts em uma operação para desmantelar o cartel de Santa Blanca. Planeje infiltrações com drones, atravesse a Bolívia em veículos terrestres e aéreos e cumpra missões em campanha solo ou em modo cooperativo online.',
    cover_url = 'https://staticctf.ubisoft.com/J3yJr34U2pZ2Ieem48Dwy9uqj5PNUQTn/1uU7lXYO5j5cLOqkbWSFRb/a21600951dfe27fbb701aae96f5d33b4/GRW_StandardEdition.jpg',
    banner_url = 'https://staticctf.ubisoft.com/J3yJr34U2pZ2Ieem48Dwy9uqj5PNUQTn/2Go9TIgH5AKNVBZvswccrU/25289c7b5df33a0fcf9e1c5ea690c282/Herobanner_Ghost_Recon_Wildlands.webp'
where exists (
    select 1
    from public.game_launch_scripts s
    where s.game_id = g.id
      and s.title_id = 'CUSA02902'
      and s.detection_approved_at is not null
);
