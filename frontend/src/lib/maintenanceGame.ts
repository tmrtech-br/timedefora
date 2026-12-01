/** Regras do minigame da página de manutenção (sem DOM, para poder testar). */
export const WORLD = { width: 600, height: 190, ground: 160 };
export const HERO = { x: 56, width: 40, height: 34 };
const GRAVITY = 0.5;
const JUMP = -9.2;
const START_SPEED = 4.2;
const MAX_SPEED = 9;

export type Kind = 'tapes' | 'tv' | 'bin' | 'disc';
/** `lift` é a distância entre o chão e a base do obstáculo (só o disco voa). */
export const SIZES: Record<Kind, { width: number; height: number; lift: number }> = {
  tapes: { width: 28, height: 30, lift: 0 },
  tv: { width: 36, height: 34, lift: 0 },
  bin: { width: 30, height: 26, lift: 0 },
  disc: { width: 26, height: 14, lift: 44 },
};
export type Obstacle = { x: number; kind: Kind };
export type Game = { y: number; velocity: number; speed: number; distance: number; nextGap: number; obstacles: Obstacle[]; over: boolean };

export function newGame(): Game {
  return { y: 0, velocity: 0, speed: START_SPEED, distance: 0, nextGap: 260, obstacles: [], over: false };
}

export const score = (game: Game) => Math.floor(game.distance / 12);

/** Só pula com os pés no chão. */
export function jump(game: Game) {
  if (!game.over && game.y === 0) game.velocity = JUMP;
}

export function collides(y: number, obstacle: Obstacle) {
  const size = SIZES[obstacle.kind];
  const forgiveness = 4;
  const heroBottom = WORLD.ground + y;
  const bottom = WORLD.ground - size.lift;
  return HERO.x + forgiveness < obstacle.x + size.width && HERO.x + HERO.width - forgiveness > obstacle.x
    && heroBottom - HERO.height + forgiveness < bottom && heroBottom - forgiveness > bottom - size.height;
}

/** Avança um quadro de 1/60 s. */
export function step(game: Game, random: () => number = Math.random) {
  if (game.over) return;
  game.velocity += GRAVITY;
  game.y += game.velocity;
  if (game.y >= 0) { game.y = 0; game.velocity = 0; }
  game.speed = Math.min(MAX_SPEED, game.speed + 0.0012);
  game.distance += game.speed;
  game.nextGap -= game.speed;
  for (const obstacle of game.obstacles) obstacle.x -= game.speed;
  game.obstacles = game.obstacles.filter((o) => o.x + SIZES[o.kind].width > 0);
  if (game.nextGap <= 0) {
    const kinds: Kind[] = score(game) > 250 ? ['tapes', 'tv', 'bin', 'disc'] : ['tapes', 'tv', 'bin'];
    game.obstacles.push({ x: WORLD.width, kind: kinds[Math.floor(random() * kinds.length)] });
    // O intervalo mínimo cresce com a velocidade para sempre haver tempo de pousar e pular de novo.
    game.nextGap = game.speed * 48 + 60 + random() * 200;
  }
  game.over = game.obstacles.some((o) => collides(game.y, o));
}
