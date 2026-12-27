// Figures for the pipeline theater: the Ditto Pixel (submitted agents) and
// the Paper person (data generators).
//
// The Pixel is ditto-app's agent avatar (src/components/shell/PixelAvatar.tsx):
// a holographic head in one of eight colours and seven shapes, a white
// hollow-eyed face, and an optional role prop. Its shapes, palettes, face
// and props are copied from there; the theater poses the face with CSS so a
// stage of a dozen characters stays cheap. The Paper person keeps the Paper
// family from ditto-app's design draft (ditto-assistant/ditto-app#3482;
// DITTO-1527): the floating mitten hand from PaperWorkScene.tsx and the face
// rig from src/assets/paperditto-live.svg.
//
// Every figure draws in its own 100-unit box (the person is 100 × 140) and
// is placed by the caller's transform. A Pixel paints with its own palette;
// a person scopes a brand-kit tint (`data-ditto-theme` + light mode, as
// ditto-app does), so both keep their colours on a dark dashboard.
import { For, Match, Show, Switch } from "solid-js";
import type { JSX } from "solid-js";

import type { DittoPersona, HumanPersona } from "./persona";
import { HAIR_INKS, SKINS, describeDitto } from "./persona";
import {
  PIXEL_COLORS,
  PIXEL_PALETTES,
  PIXEL_SHAPES,
  PIXEL_SHAPE_PATHS,
  pixelClipId,
  pixelFillId,
  type PixelPalette,
  type PixelProp,
} from "./pixel";

export type Mood = "idle" | "focus" | "cheer" | "bonk" | "worried" | "sleepy";

/** Shared definitions (one holographic fill per colour, one clip per
 * shape); render once per page that shows a Pixel. */
export function PaperDefs(): JSX.Element {
  return (
    <svg class="theater-defs" width="0" height="0" aria-hidden="true">
      <defs>
        <For each={PIXEL_COLORS}>
          {(color) => {
            const palette = PIXEL_PALETTES[color];
            return (
              <radialGradient id={pixelFillId(color)} cx="36%" cy="30%" r="72%" fx="34%" fy="28%">
                <stop offset="0%" stop-color={palette.mid} stop-opacity="0.92" />
                <stop offset="68%" stop-color={palette.core} stop-opacity="0.96" />
                <stop offset="100%" stop-color={palette.mid} stop-opacity="0.72" />
              </radialGradient>
            );
          }}
        </For>
        <For each={PIXEL_SHAPES}>
          {(shape) => (
            <clipPath id={pixelClipId(shape)}>
              <path d={PIXEL_SHAPE_PATHS[shape]} />
            </clipPath>
          )}
        </For>
      </defs>
    </svg>
  );
}

/** The Pixel face (ditto-app `PixelFaceDetailed`, calm pose). Moods pose
 * these features with CSS, the same classes the Paper face uses. */
function PixelFace(): JSX.Element {
  return (
    <g class="pf-face px-face">
      <path class="pf-brow pf-brow-l" d="M 29 36 Q 36 32 43 35" />
      <path class="pf-brow pf-brow-r" d="M 57 35 Q 64 32 71 36" />
      <g class="pf-eyes">
        <g class="pf-eye">
          <circle cx="36" cy="51" r="7.2" />
          <circle class="pf-glint" cx="37.8" cy="49.5" r="2.2" />
        </g>
        <g class="pf-eye">
          <circle cx="64" cy="51" r="7.2" />
          <circle class="pf-glint" cx="65.8" cy="49.5" r="2.2" />
        </g>
      </g>
      <ellipse class="px-cheek" cx="25" cy="61" rx="4.2" ry="2.4" />
      <ellipse class="px-cheek" cx="75" cy="61" rx="4.2" ry="2.4" />
      <g class="pf-mouth">
        <path class="pf-smile" d="M 39 66 Q 50 75 61 66" />
        <path class="pf-grin" d="M 37 64 Q 50 78 63 64" />
        <circle class="pf-gasp" cx="50" cy="69" r="5" />
      </g>
    </g>
  );
}

/** Props drawn behind the head (ditto-app `PixelPropBehind`). */
function PixelPropBehind(props: { prop: PixelProp; palette: PixelPalette }): JSX.Element {
  return (
    <Show when={props.prop === "hoodie"}>
      <path
        class="px-prop"
        d="M 10 64 C 6 36 16 1 50 1 C 84 1 94 36 90 64 C 87 82 76 96 50 97 C 24 96 13 82 10 64 Z"
        fill={props.palette.core}
        fill-opacity="0.72"
        stroke={props.palette.rim}
        stroke-width="2.2"
        stroke-opacity="0.7"
      />
    </Show>
  );
}

/** Role props drawn over the head (ditto-app `PixelPropFront`). */
function PixelPropFront(props: { prop: PixelProp; palette: PixelPalette }): JSX.Element {
  return (
    <g class="px-prop">
      <Switch>
        <Match when={props.prop === "headset"}>
          <path
            d="M 11 50 C 11 10 89 10 89 50"
            fill="none"
            stroke="#F5C451"
            stroke-width="4.2"
            stroke-linecap="round"
          />
          <rect x="4" y="42" width="11" height="22" rx="5.5" fill="#F5C451" />
          <rect x="85" y="42" width="11" height="22" rx="5.5" fill="#F5C451" />
          <path
            d="M 10 61 Q 18 76 34 75"
            fill="none"
            stroke="#F5C451"
            stroke-width="3"
            stroke-linecap="round"
          />
          <circle cx="35" cy="75" r="3.4" fill="#FFF3C4" />
        </Match>
        <Match when={props.prop === "readers"}>
          <g fill="none" stroke="#F5C451">
            <circle cx="36" cy="52" r="11.5" stroke-width="2.8" />
            <circle cx="64" cy="52" r="11.5" stroke-width="2.8" />
            <path d="M 47.5 52 Q 50 49.5 52.5 52" stroke-width="2.6" stroke-linecap="round" />
          </g>
          <g transform="translate(81 12) rotate(34)">
            <rect x="-3" y="-12" width="6" height="19" rx="1.5" fill="#F5C451" />
            <polygon points="-3,7 3,7 0,13" fill="#FFF3C4" />
            <rect x="-3" y="-15" width="6" height="4" rx="1.5" fill="#F489B8" />
          </g>
        </Match>
        <Match when={props.prop === "beret"}>
          <path
            d="M 17 20 C 16 4 46 -4 76 4 C 89 8 92 17 82 21 C 62 18 35 18 17 20 Z"
            fill="#6D4EC9"
            stroke="#C4ABFF"
            stroke-width="2"
          />
          <path d="M 49 2 L 52 -5" stroke="#C4ABFF" stroke-width="3" stroke-linecap="round" />
        </Match>
        <Match when={props.prop === "cansmax"}>
          <path
            d="M 10 50 C 10 6 90 6 90 50"
            fill="none"
            stroke="#F1F5F9"
            stroke-width="5"
            stroke-linecap="round"
          />
          <rect
            x="2"
            y="38"
            width="13"
            height="27"
            rx="6.5"
            fill="#F8FAFC"
            stroke="#CBD5E1"
            stroke-width="1.5"
          />
          <rect
            x="85"
            y="38"
            width="13"
            height="27"
            rx="6.5"
            fill="#F8FAFC"
            stroke="#CBD5E1"
            stroke-width="1.5"
          />
        </Match>
        <Match when={props.prop === "bowtie"}>
          <path
            d="M 35 89 L 48 95 L 35 101 Z M 65 89 L 52 95 L 65 101 Z"
            fill="#F489B8"
            stroke="#FFE4F1"
            stroke-width="1.5"
            stroke-linejoin="round"
          />
          <circle cx="50" cy="95" r="4" fill="#FFE4F1" />
        </Match>
        <Match when={props.prop === "scholar"}>
          <polygon
            points="50,-8 87,7 50,20 13,7"
            fill="#283552"
            stroke="#FAD270"
            stroke-width="2.2"
            stroke-linejoin="round"
          />
          <path d="M 79 11 L 79 25" stroke="#FAD270" stroke-width="2.4" stroke-linecap="round" />
          <circle cx="79" cy="26" r="3" fill="#FAD270" />
          <g fill="none" stroke="#FAD270">
            <circle cx="36" cy="52" r="11" stroke-width="2.6" />
            <circle cx="64" cy="52" r="11" stroke-width="2.6" />
            <path d="M 47 52 L 53 52" stroke-width="2.4" stroke-linecap="round" />
          </g>
        </Match>
        <Match when={props.prop === "tie"}>
          <path
            d="M 35 88 L 46 95 L 50 90 L 54 95 L 65 88"
            fill="none"
            stroke="#FFFFFF"
            stroke-width="3"
            stroke-linecap="round"
            stroke-linejoin="round"
          />
          <polygon
            points="46,93 54,93 57,108 50,113 43,108"
            fill="#6D5CE7"
            stroke="#E2E8F0"
            stroke-width="1.6"
            stroke-linejoin="round"
          />
        </Match>
        <Match when={props.prop === "hoodie"}>
          <path
            d="M 37 91 L 34 108 M 63 91 L 66 108"
            stroke={props.palette.rim}
            stroke-width="2.8"
            stroke-linecap="round"
          />
          <circle cx="34" cy="109" r="2.2" fill="#FFFFFF" />
          <circle cx="66" cy="109" r="2.2" fill="#FFFFFF" />
        </Match>
        <Match when={props.prop === "toque"}>
          <path
            d="M 27 14 C 19 8 23 -6 36 -5 C 40 -14 60 -14 64 -5 C 77 -6 81 8 73 14 L 71 22 L 29 22 Z"
            fill="#F8FAFC"
            stroke="#CBD5E1"
            stroke-width="1.8"
            stroke-linejoin="round"
          />
          <path
            d="M 34 89 Q 50 100 66 89 L 50 104 Z"
            fill="#F26B5B"
            stroke="#FFD6D0"
            stroke-width="1.4"
            stroke-linejoin="round"
          />
        </Match>
        <Match when={props.prop === "hardhat"}>
          <path
            d="M 18 22 C 20 -2 80 -2 82 22 Z"
            fill="#F5C451"
            stroke="#FFE89E"
            stroke-width="2"
            stroke-linejoin="round"
          />
          <path d="M 11 22 L 89 22" stroke="#F5C451" stroke-width="5" stroke-linecap="round" />
          <path
            d="M 45 2 L 45 19 M 55 2 L 55 19"
            stroke="#C4841B"
            stroke-width="2"
            stroke-linecap="round"
          />
        </Match>
      </Switch>
    </g>
  );
}

/** The Paper face features (worn by Paper people) in their native 96-unit rig. */
function DittoFace(props: { eyewear: number }): JSX.Element {
  return (
    <g class="pf-face" transform="scale(1.0417)">
      <path class="pf-brow pf-brow-l" d="M25.32 27.88Q33.72 22.42 42.12 25.78" />
      <path class="pf-brow pf-brow-r" d="M70.68 27.88Q62.28 22.42 53.88 25.78" />
      <g class="pf-eyes" data-eyewear={props.eyewear}>
        <g class="pf-eye">
          <circle cx="33.09" cy="45.94" r="12.18" />
          <circle class="pf-glint" cx="28.71" cy="41.56" r="3.65" />
        </g>
        <g class="pf-eye">
          <circle cx="62.91" cy="45.94" r="12.18" />
          <circle class="pf-glint" cx="58.53" cy="41.56" r="3.65" />
        </g>
      </g>
      <g class="pf-mouth">
        <path class="pf-smile" d="M40.02 66.1C43.17 70.86 52.83 70.86 55.98 66.1" />
        <path
          class="pf-grin"
          d="M40.02 66.1C43.17 70.86 52.83 70.86 55.98 66.1C58 79.5 38 79.5 40.02 66.1Z"
        />
        <ellipse class="pf-gasp" cx="48" cy="69" rx="5.5" ry="6.5" />
      </g>
    </g>
  );
}

/** Little four-point stars that circle a bonked head. */
export function DizzyStars(): JSX.Element {
  return (
    <g class="pf-dizzy" aria-hidden="true">
      <For each={[0, 1, 2]}>
        {(index) => (
          <path
            class="pf-star"
            style={{ "--i": index }}
            d="M0-5 1.4-1.4 5 0 1.4 1.4 0 5-1.4 1.4-5 0-1.4-1.4Z"
          />
        )}
      </For>
    </g>
  );
}

export interface FigureProps {
  /** Top-left of the figure's box, in the scene's units. */
  x: number;
  y: number;
  /** Rendered width of the 100-unit box. */
  size: number;
  mood?: Mood;
  /** Plays the idle bob and blink (also gated by the theater's play state). */
  alive?: boolean;
  /** Mirror the figure horizontally (faces left). */
  flip?: boolean;
  class?: string;
  children?: JSX.Element;
}

/** A Ditto Pixel. `children` render inside the figure's 100-unit box,
 * above the head, for props and hands that should move with it. */
export function PixelDitto(
  props: FigureProps & {
    persona: DittoPersona;
    /** Assembly progress on the factory line: a blank hologram, a coloured
     * Pixel with its face, or the finished Pixel with its prop (default). */
    build?: "blank" | "painted" | "done";
    /** Small inline use: drop the grid, gloss and prop, as ditto-app does
     * for Pixels of 44 px and under. */
    compact?: boolean;
  },
): JSX.Element {
  const scale = (): number => props.size / 100;
  const palette = (): PixelPalette => PIXEL_PALETTES[props.persona.color];
  const shape = (): string => PIXEL_SHAPE_PATHS[props.persona.shape];
  const build = (): "blank" | "painted" | "done" => props.build ?? "done";
  const showProp = (): boolean => !props.compact && build() === "done";
  return (
    <g
      class={"pf pf-ditto pf-pixel " + (props.class ?? "")}
      transform={`translate(${props.x} ${props.y}) scale(${scale()})`}
      data-ditto-theme="tide"
      data-ditto-mode="light"
      data-pixel-color={props.persona.color}
      data-pixel-shape={props.persona.shape}
      data-pixel-prop={props.persona.prop}
      data-mood={props.mood ?? "idle"}
      data-build={build()}
      data-alive={props.alive ? "true" : undefined}
      style={{
        "--seed-delay": `${-(props.persona.seed % 2400)}ms`,
        "--px-rim": palette().rim,
        "--px-mid": palette().mid,
        "--px-core": palette().core,
        "--px-accent": palette().accent,
      }}
    >
      <title>{describeDitto(props.persona)}</title>
      <g class="pf-bob">
        <g transform={props.flip ? "translate(100 0) scale(-1 1)" : undefined}>
          <Show when={showProp()}>
            <PixelPropBehind prop={props.persona.prop} palette={palette()} />
          </Show>
          <path
            class="px-head"
            d={shape()}
            fill={build() === "blank" ? undefined : `url(#${pixelFillId(props.persona.color)})`}
          />
          <Show when={!props.compact && build() !== "blank"}>
            <g class="px-holo" clip-path={`url(#${pixelClipId(props.persona.shape)})`}>
              <path
                d="M 24 0 V 100 M 41 0 V 100 M 59 0 V 100 M 76 0 V 100 M 0 26 H 100 M 0 43 H 100 M 0 60 H 100 M 0 77 H 100"
                stroke={palette().grid}
                stroke-width="1.35"
                fill="none"
              />
              <ellipse
                cx="36"
                cy="25"
                rx="22"
                ry="10"
                transform="rotate(-18 36 25)"
                fill="#FFFFFF"
                opacity="0.14"
              />
            </g>
          </Show>
          <path class="px-rim" d={shape()} stroke-width={props.compact ? 3 : 3.6} />
          <Show when={build() !== "blank"}>
            <PixelFace />
          </Show>
          <Show when={showProp()}>
            <PixelPropFront prop={props.persona.prop} palette={palette()} />
          </Show>
        </g>
        <Show when={props.mood === "bonk"}>
          <g transform="translate(50 -4)">
            <DizzyStars />
          </g>
        </Show>
        {props.children}
      </g>
    </g>
  );
}

/** The Paper floating mitten hand (ditto-app PaperWorkScene `Hand`), drawn in
 * a 48-unit box centred on (x, y). */
export function PaperHand(props: {
  x: number;
  y: number;
  size?: number;
  rotate?: number;
  point?: boolean;
  fill?: string;
  class?: string;
}): JSX.Element {
  const s = (): number => (props.size ?? 30) / 48;
  // The outer group carries no transform attribute, so CSS can move the
  // hand for a pose without clobbering its placement.
  return (
    <g
      class={"pf-hand " + (props.class ?? "")}
      style={props.fill ? { "--hand-fill": props.fill } : undefined}
    >
      <g
        transform={`translate(${props.x} ${props.y}) rotate(${props.rotate ?? 0}) scale(${s()}) translate(-24 -26)`}
      >
        <path
          d={
            props.point
              ? "M16 29V7a3.5 3.5 0 0 1 7 0v14c0-5 7-5 7 0 1-4 7-3 7 1v4c7-2 7 4 4 8l-8 10H20L9 33c-5-6 1-10 7-4Z"
              : "M14 28V15a3.5 3.5 0 0 1 7 0V8a3.5 3.5 0 0 1 7 0v7a3.5 3.5 0 0 1 7 0v5a3.5 3.5 0 0 1 7 0v12c0 8-6 13-14 13h-4c-5 0-8-2-12-7l-6-7c-4-5 1-10 5-6Z"
          }
        />
        <path d="M21 28v5m7-8v7m7-5v5" fill="none" opacity=".4" />
      </g>
    </g>
  );
}

function Hair(props: { style: number }): JSX.Element {
  return (
    <Switch>
      <Match when={props.style === 0}>
        <path d="M27 30c0-15 10-21 23-21s23 6 23 21c-6-6-14-9-23-9s-17 3-23 9Z" />
      </Match>
      <Match when={props.style === 1}>
        <path d="M24 46C21 22 33 9 50 9s29 13 26 37c-3-2-5-6-5-15-8 1-21-2-28-9-3 6-9 9-14 9 0 9-2 13-5 15Z" />
      </Match>
      <Match when={props.style === 2}>
        <circle cx="50" cy="6" r="8" />
        <path d="M27 31c0-14 10-21 23-21s23 7 23 21c-7-7-15-10-23-10s-16 3-23 10Z" />
      </Match>
      <Match when={props.style === 3}>
        <path d="M24 34c-6-6-2-15 5-15-1-8 8-13 14-9 4-6 14-6 17 0 7-3 15 2 13 9 7 1 9 10 3 15-3-6-8-9-12-9-6 3-21 3-28 0-5 0-9 3-12 9Z" />
      </Match>
      <Match when={props.style === 4}>
        <path d="M26 30l3-14 6 6 4-12 6 9 6-11 4 11 7-8 2 11 7-4-2 12c-6-5-15-8-23-8s-16 3-20 8Z" />
      </Match>
      <Match when={props.style === 5}>
        <path d="M26 30C26 15 36 8 50 8s24 7 24 22Z" fill="var(--ditto-selection)" />
        <rect x="23" y="25" width="54" height="9" rx="4.5" fill="var(--ditto-paper-raised)" />
        <circle cx="50" cy="6" r="5" fill="var(--ditto-paper-raised)" />
      </Match>
    </Switch>
  );
}

/** A Paper person: a data generator, drawn in the Paper style as a
 * cartoony human because generators write humanlike memory traces. */
export function PaperHuman(
  props: FigureProps & { persona: HumanPersona; throwing?: boolean },
): JSX.Element {
  const scale = (): number => props.size / 100;
  const skin = (): string => SKINS[props.persona.skin]!;
  return (
    <g
      class={"pf pf-human " + (props.class ?? "")}
      transform={`translate(${props.x} ${props.y}) scale(${scale()})`}
      data-ditto-theme={props.persona.shirt}
      data-ditto-mode="light"
      data-mood={props.mood ?? "idle"}
      data-alive={props.alive ? "true" : undefined}
      data-throwing={props.throwing ? "true" : undefined}
      style={{
        "--seed-delay": `${-(props.persona.seed % 2400)}ms`,
        "--skin": skin(),
        "--hair": HAIR_INKS[props.persona.hairInk]!,
      }}
    >
      <g class="pf-bob">
        <g transform={props.flip ? "translate(100 0) scale(-1 1)" : undefined}>
          {/* Legs and shoes. */}
          <rect class="pf-leg" x="36" y="100" width="11" height="26" rx="5" />
          <rect class="pf-leg" x="53" y="100" width="11" height="26" rx="5" />
          <path class="pf-shoe" d="M32 128c0-5 4-6 9-6h7v7H33Z" />
          <path class="pf-shoe" d="M52 122h7c5 0 9 1 9 6l-1 1H52Z" />
          {/* Shirt: the generator's paper tint, with a folded collar. */}
          <path class="pf-shirt" d="M26 70c4-10 14-14 24-14s20 4 24 14l5 34H21Z" />
          <path class="pf-collar" d="M41 57l9 10 9-10" />
          <Show when={props.persona.prop === 0}>
            <g class="pf-clipboard">
              <rect x="38" y="74" width="24" height="28" rx="2" />
              <rect x="45" y="71" width="10" height="6" rx="2" class="pf-clip" />
              <path d="M43 84h14M43 90h14M43 96h9" fill="none" opacity=".5" />
            </g>
          </Show>
          {/* Head. */}
          <circle class="pf-head" cx="50" cy="34" r="23" />
          <circle class="pf-ear" cx="27.5" cy="37" r="4.5" />
          <circle class="pf-ear" cx="72.5" cy="37" r="4.5" />
          <g transform="translate(29.8 15.5) scale(0.42)">
            <DittoFace eyewear={props.persona.prop === 2 ? 1 : 0} />
          </g>
          <g class="pf-hair">
            <Hair style={props.persona.hair} />
          </g>
          <Show when={props.persona.prop === 1}>
            <g class="pf-headset">
              <path d="M27 34C25 10 75 10 73 34" fill="none" stroke-width="3" />
              <rect x="22" y="30" width="7" height="13" rx="3.5" />
              <path d="M25 43q2 10 14 10" fill="none" />
            </g>
          </Show>
          <Show when={props.persona.prop === 2}>
            <g class="pf-specs" fill="none">
              <circle cx="43.6" cy="35.2" r="6.2" />
              <circle cx="56.4" cy="35.2" r="6.2" />
              <path d="M49.4 34.4q.6-.8 1.2 0" />
            </g>
          </Show>
          <Show when={props.persona.prop === 3}>
            <g class="pf-pencil" transform="rotate(-30 74 22)">
              <rect x="70" y="8" width="6" height="22" rx="1" />
              <path d="M70 30l3 6 3-6Z" />
            </g>
          </Show>
        </g>
        {props.children}
      </g>
    </g>
  );
}

/** A small inline figure for tables and labels (an HTML `<svg>`). */
export function MiniDitto(props: { persona: DittoPersona; size?: number }): JSX.Element {
  return (
    <svg
      class="theater-mini"
      viewBox="-4 -4 108 108"
      width={props.size ?? 22}
      height={props.size ?? 22}
      aria-hidden="true"
    >
      <PixelDitto persona={props.persona} x={0} y={0} size={100} compact />
    </svg>
  );
}

export function MiniHuman(props: { persona: HumanPersona; size?: number }): JSX.Element {
  return (
    <svg
      class="theater-mini"
      viewBox="14 0 72 72"
      width={props.size ?? 22}
      height={props.size ?? 22}
      aria-hidden="true"
    >
      <PaperHuman persona={props.persona} x={0} y={0} size={100} />
    </svg>
  );
}
