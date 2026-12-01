import { describe, expect, it } from "vitest";

import { PIXEL_COLORS, PIXEL_PROPS, PIXEL_SHAPES } from "./pixel";
import {
  HAIRSTYLES,
  HUMAN_PROPS,
  SKINS,
  TONES,
  agentPersona,
  describeDitto,
  hashSeed,
  humanPersona,
  personaKey,
  seededRandom,
} from "./persona";

const IDS = Array.from(
  { length: 400 },
  (_, i) => `00000000-0000-4000-8000-${String(i).padStart(12, "0")}`,
);

describe("persona picker", () => {
  it("hashes text stably (FNV-1a)", () => {
    expect(hashSeed("")).toBe(0x811c9dc5);
    expect(hashSeed("a")).toBe(0xe40c292c);
    expect(hashSeed("ditto")).toBe(hashSeed("ditto"));
    expect(hashSeed("ditto")).not.toBe(hashSeed("Ditto"));
  });

  it("draws a reproducible sequence in [0, 1)", () => {
    const a = seededRandom(42);
    const b = seededRandom(42);
    const first = Array.from({ length: 5 }, () => a());
    expect(Array.from({ length: 5 }, () => b())).toEqual(first);
    for (const value of first) {
      expect(value).toBeGreaterThanOrEqual(0);
      expect(value).toBeLessThan(1);
    }
  });

  it("gives an agent the same Ditto Pixel every time", () => {
    const id = "c77140d8-3ac5-42c3-8f5c-a99cd283365d";
    expect(agentPersona(id)).toEqual(agentPersona(id));
    expect(humanPersona(id)).toEqual(humanPersona(id));
  });

  it("keys a persona on the submission id, falling back to its name", () => {
    expect(personaKey("abc", "vesper")).toBe("abc");
    expect(personaKey(null, "vesper")).toBe("vesper");
    expect(personaKey(undefined, null)).toBe("anonymous");
  });

  it("only picks from the Pixel and Paper catalogues", () => {
    for (const id of IDS) {
      const ditto = agentPersona(id);
      expect(PIXEL_COLORS).toContain(ditto.color);
      expect(PIXEL_SHAPES).toContain(ditto.shape);
      expect(PIXEL_PROPS).toContain(ditto.prop);
      const human = humanPersona(id);
      expect(human.skin).toBeLessThan(SKINS.length);
      expect(human.hair).toBeLessThan(HAIRSTYLES.length);
      expect(human.prop).toBeLessThan(HUMAN_PROPS.length);
      expect(TONES).toContain(human.shirt);
    }
  });

  it("spreads agents across every Pixel colour, shape and prop, and people across every skin", () => {
    const colors = new Set(IDS.map((id) => agentPersona(id).color));
    const shapes = new Set(IDS.map((id) => agentPersona(id).shape));
    const props = new Set(IDS.map((id) => agentPersona(id).prop));
    const skins = new Set(IDS.map((id) => humanPersona(id).skin));
    expect(colors.size).toBe(PIXEL_COLORS.length);
    expect(shapes.size).toBe(PIXEL_SHAPES.length);
    expect(props.size).toBe(PIXEL_PROPS.length);
    expect(skins.size).toBe(SKINS.length);
    // Props stay quiet, as in ditto-app: about a third of agents wears none.
    const bare = IDS.filter((id) => agentPersona(id).prop === "none").length;
    expect(bare).toBeGreaterThan(IDS.length * 0.2);
    expect(bare).toBeLessThan(IDS.length * 0.5);
  });

  it("picks a generator's person independently of an agent with the same id", () => {
    const id = IDS[7]!;
    expect(agentPersona(id).seed).not.toBe(humanPersona(id).seed);
  });

  it("describes a persona in words", () => {
    expect(describeDitto({ seed: 1, color: "violet", shape: "ears", prop: "cansmax" })).toBe(
      "violet ears Pixel, headphones",
    );
    expect(describeDitto({ seed: 1, color: "tide", shape: "round", prop: "none" })).toBe(
      "tide round Pixel",
    );
  });
});
