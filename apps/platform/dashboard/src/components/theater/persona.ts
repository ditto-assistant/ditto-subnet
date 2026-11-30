// Deterministic personas for the pipeline theater.
//
// Every submitted agent becomes a Ditto Pixel and every data generator a
// Paper person. The look is picked from a fixed catalogue by a seed derived
// from the submission's id, so the same agent wears the same colour, shape
// and prop on every visit, on every device, with nothing stored. The agent
// catalogue is ditto-app's Pixel family (see pixel.ts); the people keep the
// Paper style of ditto-app's design draft ditto-assistant/ditto-app#3482.

import {
  PIXEL_COLORS,
  PIXEL_PROP_LABELS,
  PIXEL_SHAPES,
  WEIGHTED_PROPS,
  type PixelColor,
  type PixelProp,
  type PixelShape,
} from "./pixel";

/** Brand-kit tints the Paper people's shirts paint with (ditto-app `tones`). */
export const TONES = ["tide", "signal", "vermilion", "parchment", "carbon"] as const;
export type Tone = (typeof TONES)[number];

export interface DittoPersona {
  seed: number;
  color: PixelColor;
  shape: PixelShape;
  prop: PixelProp;
}

/** Skin, hair and shirt for a Paper person: generators write humanlike
 * memory traces, so they are drawn as people in the same paper style. */
export const SKINS = [
  "oklch(91% 0.035 70)",
  "oklch(83% 0.06 60)",
  "oklch(72% 0.08 52)",
  "oklch(58% 0.085 45)",
  "oklch(45% 0.07 40)",
] as const;
export const HAIR_INKS = [
  "oklch(24% 0.02 50)",
  "oklch(40% 0.07 50)",
  "oklch(60% 0.13 42)",
  "oklch(84% 0.09 88)",
  "oklch(80% 0.008 270)",
] as const;
export const HAIRSTYLES = ["Crop", "Bob", "Bun", "Curls", "Spikes", "Beanie"] as const;
export const HUMAN_PROPS = ["Clipboard", "Headset", "Glasses", "Pencil"] as const;

export interface HumanPersona {
  seed: number;
  skin: number;
  hair: number;
  hairInk: number;
  shirt: Tone;
  prop: number;
}

/** FNV-1a over UTF-16 code units: small, stable and good enough to spread
 * UUIDs and names across a catalogue. */
export function hashSeed(text: string): number {
  let hash = 0x811c9dc5;
  for (let index = 0; index < text.length; index++) {
    hash ^= text.charCodeAt(index);
    hash = Math.imul(hash, 0x01000193);
  }
  return hash >>> 0;
}

/** mulberry32: a seeded generator so one seed yields several independent
 * picks without the correlation of slicing one hash into bit fields. */
export function seededRandom(seed: number): () => number {
  let state = seed >>> 0;
  return () => {
    state = (state + 0x6d2b79f5) >>> 0;
    let t = state;
    t = Math.imul(t ^ (t >>> 15), t | 1);
    t ^= t + Math.imul(t ^ (t >>> 7), t | 61);
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}

function pick(random: () => number, count: number): number {
  return Math.min(count - 1, Math.floor(random() * count));
}

/** The persona key for a submission: its id when known (unique per
 * submission and stable across renames), else its name. */
export function personaKey(id: string | null | undefined, name?: string | null): string {
  return String(id || name || "anonymous");
}

export function agentPersona(key: string): DittoPersona {
  const seed = hashSeed("ditto:" + key);
  const random = seededRandom(seed);
  return {
    seed,
    color: PIXEL_COLORS[pick(random, PIXEL_COLORS.length)]!,
    shape: PIXEL_SHAPES[pick(random, PIXEL_SHAPES.length)]!,
    prop: WEIGHTED_PROPS[pick(random, WEIGHTED_PROPS.length)]!,
  };
}

export function humanPersona(key: string): HumanPersona {
  const seed = hashSeed("human:" + key);
  const random = seededRandom(seed);
  return {
    seed,
    skin: pick(random, SKINS.length),
    hair: pick(random, HAIRSTYLES.length),
    hairInk: pick(random, HAIR_INKS.length),
    shirt: TONES[pick(random, TONES.length)]!,
    prop: pick(random, HUMAN_PROPS.length),
  };
}

/** One sentence describing a persona, for titles and text alternatives. */
export function describeDitto(persona: DittoPersona): string {
  const parts = [persona.color + " " + persona.shape + " Pixel"];
  if (persona.prop !== "none") parts.push(PIXEL_PROP_LABELS[persona.prop]);
  return parts.join(", ");
}
