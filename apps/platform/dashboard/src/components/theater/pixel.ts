// The Ditto Pixel catalogue the pipeline theater paints agents with.
//
// Ported from ditto-app's Pixel avatar (src/components/shell/PixelAvatar.tsx,
// "Pixel as many Dittos", Nov 2026): eight holographic colours, seven head
// shapes and ten role props. Same organisation; the palette hex values and
// shape paths are copied verbatim so a Pixel on dittobench.ai matches the
// Pixel in the app. Shapes draw in a 100-unit box.

export const PIXEL_COLORS = [
  "tide",
  "signal",
  "amber",
  "coral",
  "violet",
  "sky",
  "rose",
  "silver",
] as const;
export type PixelColor = (typeof PIXEL_COLORS)[number];

export const PIXEL_SHAPES = ["round", "squircle", "tall", "wide", "drop", "ears", "bean"] as const;
export type PixelShape = (typeof PIXEL_SHAPES)[number];

export const PIXEL_PROPS = [
  "none",
  "headset",
  "readers",
  "beret",
  "cansmax",
  "bowtie",
  "scholar",
  "tie",
  "hoodie",
  "toque",
  "hardhat",
] as const;
export type PixelProp = (typeof PIXEL_PROPS)[number];

/** Human-readable prop names, for text alternatives. */
export const PIXEL_PROP_LABELS: Record<PixelProp, string> = {
  none: "",
  headset: "headset",
  readers: "reading glasses",
  beret: "beret",
  cansmax: "headphones",
  bowtie: "bow tie",
  scholar: "mortarboard",
  tie: "tie",
  hoodie: "hoodie",
  toque: "chef's hat",
  hardhat: "hard hat",
};

export interface PixelPalette {
  rim: string;
  mid: string;
  core: string;
  grid: string;
  accent: string;
}

export const PIXEL_PALETTES: Record<PixelColor, PixelPalette> = {
  tide: {
    rim: "#8CF7FA",
    mid: "#24AEB9",
    core: "#0B2236",
    grid: "rgba(123, 242, 245, 0.22)",
    accent: "#5CE1E6",
  },
  signal: {
    rim: "#86F7B8",
    mid: "#1FA661",
    core: "#0A2E1D",
    grid: "rgba(115, 242, 172, 0.22)",
    accent: "#5AE89A",
  },
  amber: {
    rim: "#FDE08D",
    mid: "#C4841B",
    core: "#352408",
    grid: "rgba(250, 210, 112, 0.22)",
    accent: "#F5C451",
  },
  coral: {
    rim: "#FCB4A2",
    mid: "#C4553B",
    core: "#381813",
    grid: "rgba(248, 159, 135, 0.22)",
    accent: "#F2886E",
  },
  violet: {
    rim: "#D0BFFF",
    mid: "#7855D4",
    core: "#21163E",
    grid: "rgba(196, 171, 255, 0.24)",
    accent: "#A78BFA",
  },
  sky: {
    rim: "#A3D4FF",
    mid: "#347CDD",
    core: "#0E2240",
    grid: "rgba(142, 201, 255, 0.22)",
    accent: "#6BB4FF",
  },
  rose: {
    rim: "#FDB9D8",
    mid: "#C54982",
    core: "#381427",
    grid: "rgba(250, 168, 204, 0.22)",
    accent: "#F489B8",
  },
  silver: {
    rim: "#E5EEF8",
    mid: "#7A8BA1",
    core: "#1C232F",
    grid: "rgba(223, 232, 244, 0.22)",
    accent: "#C8D4E2",
  },
};

export const PIXEL_SHAPE_PATHS: Record<PixelShape, string> = {
  round: "M 50 9 A 41 41 0 1 1 50 91 A 41 41 0 1 1 50 9 Z",
  squircle:
    "M 50 10 C 78 10 90 19 90 50 C 90 81 78 90 50 90 C 22 90 10 81 10 50 C 10 19 22 10 50 10 Z",
  tall: "M 50 4 C 72 4 83 22 83 51 C 83 78 71 95 50 95 C 29 95 17 78 17 51 C 17 22 28 4 50 4 Z",
  wide: "M 50 17 C 78 17 94 29 94 52 C 94 75 78 87 50 87 C 22 87 6 75 6 52 C 6 29 22 17 50 17 Z",
  drop: "M 50 3 C 56 15 88 31 88 57 C 88 80 72 93 50 93 C 28 93 12 80 12 57 C 12 31 44 15 50 3 Z",
  ears: "M 24 23 L 16 5 L 38 15 C 44 13 56 13 62 15 L 84 5 L 76 23 C 86 32 90 43 90 55 C 90 79 74 92 50 92 C 26 92 10 79 10 55 C 10 43 14 32 24 23 Z",
  bean: "M 57 9 C 80 9 91 26 89 52 C 87 79 72 93 46 92 C 22 91 9 77 11 56 C 13 38 22 31 27 22 C 32 13 41 9 57 9 Z",
};

/** Weighted props, as ditto-app hashes untitled agents: a third of the
 * crowd stays unadorned so a full stage reads calm. */
export const WEIGHTED_PROPS: readonly PixelProp[] = [
  "none",
  "none",
  "none",
  "none",
  "none",
  "readers",
  "headset",
  "hoodie",
  "cansmax",
  "beret",
  "scholar",
  "bowtie",
  "tie",
  "hardhat",
  "toque",
];

/** Shared gradient and clip ids, rendered once per page by `PaperDefs`. */
export const pixelFillId = (color: PixelColor): string => "theater-px-fill-" + color;
export const pixelClipId = (shape: PixelShape): string => "theater-px-clip-" + shape;
