// The README hero (Ruling D12): sixteen photos lie in a loose grid, lookalikes stack into
// piles, soft shots blur away, copies merge, every pile but one folds away, and the last photo, "Our pick",
// becomes the Culler logo. Built with the Web Animations API on one 6.4 s timeline that ends
// where it began, so the GIF loops without a seam.
//
// window.HERO_TILES: 16 image URLs set by the recorder, in the order of record.make_tiles:
//   0-8 three piles of three frames (frame 0 on top; the last pile holds our pick),
//   9-10 soft shots, 11-12 a copy and its twin, 13-15 photos with nothing to sort.
// window.heroReady resolves when the font and every tile have loaded and the timeline is built.
// window.heroSeek(ms) pauses every animation at `ms`, resolving after two animation frames.
"use strict";

(() => {
  const LENGTH = 6400; // ms, one loop
  const STAGE_W = 1280;
  const STAGE_H = 640;
  const TILE_W = 184;
  const TILE_H = 123;
  const GAP = 20; // across
  const ROW_GAP = 30; // down
  const PICK = 6; // tile index of our pick: frame 0 of the last pile
  const BIG = 1.7; // our pick, centre stage

  // Easings: a smooth start and stop for travel, a soft landing, a gentle lift.
  const TRAVEL = "cubic-bezier(0.65, 0, 0.35, 1)";
  const LAND = "cubic-bezier(0.22, 1, 0.36, 1)";
  const LEAVE = "cubic-bezier(0.55, 0, 0.75, 0.3)";
  const DRIFT = "cubic-bezier(0.37, 0, 0.63, 1)";
  const POP = "cubic-bezier(0.34, 1.56, 0.64, 1)";

  // A small seeded random, so every recording is the same.
  let seed = 7;
  const rand = () => {
    seed = (seed * 16807) % 2147483647;
    return (seed - 1) / 2147483646;
  };
  const between = (lo, hi) => lo + (hi - lo) * rand();

  // A loose brick grid: 5, 6 and 5 tiles.
  const rowX = (n) => {
    const total = n * TILE_W + (n - 1) * GAP;
    const x0 = (STAGE_W - total) / 2 + TILE_W / 2;
    return Array.from({ length: n }, (_, i) => x0 + i * (TILE_W + GAP));
  };
  const rowY = [STAGE_H / 2 - TILE_H - ROW_GAP, STAGE_H / 2, STAGE_H / 2 + TILE_H + ROW_GAP];
  const slot = (row, i) => ({ x: rowX(row === 1 ? 6 : 5)[i], y: rowY[row] });
  const T = (i) => slot(0, i);
  const M = (i) => slot(1, i);
  const B = (i) => slot(2, i);

  // Where each tile starts. A pile gathers on its frame 0; the copy's twin lands on the copy.
  const START = [
    M(0), T(1), B(0), //       pile A (frame 0 at M0)
    M(5), T(3), B(4), //       pile B
    M(2), T(2), B(1), //       pile C, our pick on top
    T(0), B(3), //             soft
    M(4), T(4), //             copy, twin
    M(1), M(3), B(2), //       nothing to sort
  ];
  const PILES = [[0, 1, 2], [3, 4, 5], [6, 7, 8]];
  const SOFT = [9, 10];
  const COPY = 11;
  const TWIN = 12;
  const LOOSE = [13, 14, 15];
  // How the frames under the top one fan out in a pile.
  const FAN = [
    { dx: 0, dy: 0, r: 0 },
    { dx: 9, dy: -7, r: 5 },
    { dx: -8, dy: 6, r: -4 },
  ];

  const stage = document.querySelector(".stage");
  const layer = document.querySelector(".tiles");
  const urls = Array.isArray(window.HERO_TILES) ? window.HERO_TILES : null;
  const animations = [];

  // --- building blocks -------------------------------------------------------------------

  const el = (tag, cls, text) => {
    const node = document.createElement(tag);
    if (cls) node.className = cls;
    if (text) node.textContent = text;
    return node;
  };

  // A tile's look at one moment: centre, rotation, scale, opacity, blur, size.
  const transformOf = (s) =>
    `translate(${s.x - s.w / 2}px, ${s.y - s.h / 2}px) rotate(${s.r}deg) scale(${s.s})`;

  // Keyframes from [time ms, changes, easing of the stretch that follows], each frame carrying
  // over what the one before set. Two entries at one time make a jump.
  const track = (node, base, steps, toCss) => {
    let state = { ...base };
    const frames = steps.map(([t, change, easing]) => {
      state = { ...state, ...change };
      const frame = { offset: t / LENGTH, ...toCss(state) };
      if (easing) frame.easing = easing;
      return frame;
    });
    const anim = node.animate(frames, { duration: LENGTH, iterations: Infinity, fill: "both" });
    animations.push(anim);
    return anim;
  };

  const tileCss = (s) => {
    const css = { transform: transformOf(s), opacity: s.o, filter: `blur(${s.b}px)` };
    if (s.sized) {
      css.width = `${s.w}px`;
      css.height = `${s.h}px`;
      css.borderRadius = s.radius;
      css.boxShadow = s.shadow;
    }
    return css;
  };
  const fade = (s) => ({ opacity: s.o, transform: `translateY(${s.y}px) scale(${s.s})` });

  // --- the tiles -------------------------------------------------------------------------

  const tiles = START.map((_, i) => {
    const node = el("div", "tile");
    node.style.width = `${TILE_W}px`;
    node.style.height = `${TILE_H}px`;
    node.style.zIndex = String(i === PICK ? 30 : 20 - (i % 3));
    if (urls) {
      const img = el("img");
      img.alt = "";
      img.decoding = "sync";
      img.src = urls[i];
      node.append(img);
    } else {
      node.classList.add(`box-${i % 3}`);
    }
    layer.append(node);
    return node;
  });
  const badges = PILES.map(([top]) => tiles[top].appendChild(el("span", "badge", "3")));
  const pill = tiles[PICK].appendChild(el("span", "pill", "Our pick"));
  const face = tiles[PICK].appendChild(el("span", "face"));
  const faceInk = face.appendChild(el("span", "face-ink"));
  const word = document.querySelector(".word");
  const letters = [...word.textContent].map((ch) => el("span", "", ch));
  word.replaceChildren(...letters);

  const loaded = () => {
    const font = document.fonts.load(`900 61px "Nunito Sans"`).then(() => document.fonts.ready);
    const images = [...layer.querySelectorAll("img")].map((img) =>
      img.decode().catch(() => {
        throw new Error(`hero tile did not load: ${img.src}`);
      }),
    );
    return Promise.all([font, ...images]);
  };

  // --- the timeline ----------------------------------------------------------------------

  const build = () => {
    const stageBox = stage.getBoundingClientRect();
    const dotBox = document.querySelector(".dot").getBoundingClientRect();
    const dot = {
      x: dotBox.left - stageBox.left + dotBox.width / 2,
      y: dotBox.top - stageBox.top + dotBox.height / 2,
      size: dotBox.width,
    };
    const crescent = getComputedStyle(document.documentElement).getPropertyValue("--crescent");

    const reset = (base) => ({ ...base, o: 0, s: 0.96, b: 0 });
    const loopBack = (base) => [
      [6000, reset(base)],
      [6200, {}, LAND],
      [LENGTH, { ...base, o: 1, s: 1 }],
    ];

    tiles.forEach((node, i) => {
      const at = START[i];
      const base = { x: at.x, y: at.y, r: between(-2.2, 2.2), s: 1, o: 1, b: 0, w: TILE_W, h: TILE_H };
      const look = getComputedStyle(node);
      if (i === PICK) {
        // Our pick changes size and shape on its way to becoming the dot, and drops its shadow.
        Object.assign(base, { sized: true, radius: look.borderRadius, shadow: look.boxShadow });
      }
      const noShadow = look.boxShadow.replace(/rgba?\([^)]*\)/, "transparent");
      // A tile moves only while it has something to do: every moving photo is redrawn in
      // every frame of the GIF, and the GIF has to stay under 4 MB.
      const steps = [[0, {}]];
      const pile = PILES.findIndex((p) => p.includes(i));

      if (pile >= 0) {
        const pos = PILES[pile].indexOf(i);
        const top = START[PILES[pile][0]];
        const fan = FAN[pos];
        const stacked = { x: top.x + fan.dx, y: top.y + fan.dy, r: fan.r };
        // Lookalikes slide onto their frame 0.
        const go = 1500 + pile * 70;
        steps.push([go, {}, TRAVEL], [go + 560, pos === 0 ? {} : stacked]);
        if (pile < 2) {
          const leave = 3500 + pile * 60;
          steps.push([leave, {}, LEAVE], [leave + 300, { s: 0.85, o: 0, y: stacked.y + 10 }]);
        } else if (i === PICK) {
          const centre = { x: STAGE_W / 2, y: STAGE_H / 2, r: 0 };
          steps.push(
            [3600, {}, TRAVEL],
            [4200, { ...centre, s: BIG }],
            [4500, {}, TRAVEL],
            [4950, {
              x: dot.x, y: dot.y, s: 1, w: dot.size, h: dot.size, radius: "50%", shadow: noShadow,
            }],
            [5150, {}],
            [5150, { o: 0 }],
          );
        } else {
          // The other frames of our pile tuck in behind it as it moves to the centre.
          steps.push(
            [3600, {}, TRAVEL],
            [3950, { x: STAGE_W / 2, y: STAGE_H / 2, r: fan.r * 0.5, s: BIG * 0.96, o: 0 }],
          );
        }
      } else if (SOFT.includes(i)) {
        steps.push([2500 + SOFT.indexOf(i) * 80, {}, LEAVE], [3050, { b: 9, o: 0, s: 0.94 }]);
      } else if (i === TWIN) {
        const copy = START[COPY];
        steps.push(
          [2500, {}, TRAVEL],
          [3000, { x: copy.x, y: copy.y, r: 0 }],
          [3000, { o: 0 }],
        );
      } else if (i === COPY) {
        // Holds still for its twin, takes it with a little bump, then leaves with the rest.
        steps.push(
          [2500, {}, TRAVEL],
          [3000, { r: 0 }],
          [3560, {}, LEAVE],
          [3860, { s: 0.85, o: 0, y: at.y + 10 }],
        );
      } else {
        const leave = 3500 + LOOSE.indexOf(i) * 40;
        steps.push([leave, {}, LEAVE], [leave + 300, { s: 0.85, o: 0, y: at.y + 10 }]);
      }
      steps.push(...loopBack(base));
      track(node, base, steps, tileCss);
    });

    // Each pile's count pops in once the pile has formed.
    badges.forEach((badge, k) => {
      track(badge, { o: 0, s: 0.6, y: 0 }, [
        [0, {}],
        [2150 + k * 60, {}, POP],
        [2400 + k * 60, { o: 1, s: 1.25 }],
        [3500, {}, LEAVE],
        [3700, { o: 0, s: 0.8 }],
        [LENGTH, {}],
      ], fade);
    });

    // "Our pick" arrives on the photo that stays, and leaves as it becomes the dot.
    track(pill, { o: 0, s: 0.7, y: 4 }, [
      [0, {}],
      [3950, {}, POP],
      [4250, { o: 1, s: 1, y: 0 }],
      [4520, {}, LEAVE],
      [4650, { o: 0, s: 0.9 }],
      [LENGTH, {}],
    ], fade);

    // The photo dissolves into ink, then the ink slides up and left: the sun crescent.
    track(face, { o: 0, s: 1, y: 0 }, [
      [0, {}],
      [4560, {}, DRIFT],
      [4880, { o: 1 }],
      [6000, {}],
      [6000, { o: 0 }],
      [LENGTH, {}],
    ], fade);
    track(faceInk, { t: "0px" }, [
      [0, {}],
      [4870, {}, LAND],
      [5150, { t: crescent }],
      [6000, {}],
      [6000, { t: "0px" }],
      [LENGTH, {}],
    ], (s) => ({ transform: `translate(${s.t}, ${s.t})` }));

    // The logo's own dot takes over from the pick (they look the same), "Culler" types in,
    // the tagline follows, everything holds, then fades as the photos come back.
    const endFade = () => [
      [6000, {}, LEAVE],
      [6170, { o: 0 }],
      [LENGTH, {}],
    ];
    track(document.querySelector(".dot"), { o: 0, s: 1, y: 0 }, [
      [0, {}],
      [5150, {}],
      [5150, { o: 1 }],
      ...endFade(),
    ], fade);
    letters.forEach((letter, k) => {
      const t = 5050 + k * 65;
      track(letter, { o: 0 }, [
        [0, {}],
        [t, {}, DRIFT],
        [t + 150, { o: 1 }],
        ...endFade(),
      ], (s) => ({ opacity: s.o }));
    });
    track(document.querySelector(".tagline"), { o: 0, s: 1, y: 10 }, [
      [0, {}],
      [5300, {}, LAND],
      [5750, { o: 1, y: 0 }],
      ...endFade(),
    ], fade);
  };

  const nextFrame = () => new Promise((resolve) => requestAnimationFrame(() => resolve()));

  window.heroReady = loaded().then(build);
  window.heroSeek = async (ms) => {
    await window.heroReady;
    for (const anim of animations) {
      anim.pause();
      anim.currentTime = ms;
    }
    await nextFrame();
    await nextFrame();
  };
})();
