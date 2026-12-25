import roomAtlasSvg from './assets/room-atlas.svg?raw';
import characterAtlasSvg from './assets/character-atlas.svg?raw';
import uiAtlasSvg from './assets/ui-atlas.svg?raw';

export type AtlasName = 'room' | 'character' | 'ui';
export interface SpriteCoordinate { atlas: AtlasName; x: number; y: number; width: number; height: number }
export const atlasUrls: Record<AtlasName, string> = {
  room: `data:image/svg+xml,${encodeURIComponent(roomAtlasSvg)}`,
  character: `data:image/svg+xml,${encodeURIComponent(characterAtlasSvg)}`,
  ui: `data:image/svg+xml,${encodeURIComponent(uiAtlasSvg)}`,
};

const atlasSvg: Record<AtlasName, string> = { room: roomAtlasSvg, character: characterAtlasSvg, ui: uiAtlasSvg };
const spriteUrlCache = new Map<string, string>();
function atlasBody(svg: string): string { return svg.slice(svg.indexOf('>') + 1, svg.lastIndexOf('</svg>')); }
export function spriteUrl(sprite: SpriteCoordinate): string {
  const key = `${sprite.atlas}:${sprite.x}:${sprite.y}:${sprite.width}:${sprite.height}`;
  const cached = spriteUrlCache.get(key);
  if (cached) return cached;
  const cropped = `<svg xmlns="http://www.w3.org/2000/svg" width="${sprite.width}" height="${sprite.height}" viewBox="${sprite.x} ${sprite.y} ${sprite.width} ${sprite.height}" preserveAspectRatio="none" shape-rendering="crispEdges">${atlasBody(atlasSvg[sprite.atlas])}</svg>`;
  const url = `data:image/svg+xml,${encodeURIComponent(cropped)}`;
  spriteUrlCache.set(key, url);
  return url;
}

function cell<A extends AtlasName, X extends number, Y extends number, S extends number = 32>(
  atlas: A, x: X, y: Y, size?: S,
) {
  const side = size ?? 32;
  return { atlas, x, y, width: side, height: side } as const;
}

export const sprites = {
  wall: cell('room', 0, 0),
  floor: cell('room', 32, 0),
  rug: cell('room', 64, 0),
  table: cell('room', 96, 0),

  chairFront: cell('room', 128, 0),
  chairRear: cell('room', 160, 0),
  chairLeft: cell('room', 192, 0),
  chairRight: cell('room', 224, 0),

  podium: cell('room', 0, 32),
  window: cell('room', 32, 32),
  lamp: cell('room', 64, 32),
  clock: cell('room', 96, 32),
  shelf: cell('room', 128, 40, 16),
  plant: cell('room', 160, 40, 16),
  shadow: cell('room', 224, 32),

  humanFrame: cell('character', 128, 0),
  actorShadow: cell('character', 192, 0),
  speakingAlt: cell('character', 224, 0),

  viewer: cell('ui', 0, 0),
  action: cell('ui', 32, 0),
  speaking: cell('ui', 64, 0),
  completed: cell('ui', 96, 0),
  voted: cell('ui', 128, 0),
  eliminated: cell('ui', 160, 0),
  retrying: cell('ui', 192, 0),
  error: cell('ui', 224, 0),
  bubble: cell('ui', 0, 32),
  secretCard: cell('ui', 32, 32),
  voteCard: cell('ui', 64, 32),

} as const satisfies Record<string, SpriteCoordinate>;
export function botSprite(index:number):SpriteCoordinate{return{atlas:'character',x:(index%4)*32,y:Math.floor(index/4)*32,width:32,height:32}}
