"use client";

import { Pause, Play } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { Button } from "@/components/ui/button";
import styles from "./landing.module.css";

const width = 1600;
const height = 780;
const maxCanvasPixels = 1_800_000;
const lanes = [
  {
    path: "M 310 617 C 533 596 635 353 814 370 C 943 381 1012 434 1129 416 C 1315 387 1391 148 1620 79",
    opacity: 0.59, offset: 0.19, duration: 12_500,
  },
  {
    path: "M 254 624 C 477 620 633 428 800 401 C 932 380 1015 433 1133 415 C 1300 389 1434 200 1620 128",
    opacity: 0.48, offset: 0.49, duration: 13_500,
  },
  {
    path: "M 210 631 C 452 643 633 500 820 445 C 963 403 1023 436 1135 414 C 1290 383 1464 231 1620 182",
    opacity: 0.67, offset: 0.32, duration: 11_500,
  },
  {
    path: "M 178 640 C 460 652 648 585 842 504 C 981 446 1046 434 1137 413 C 1281 380 1452 282 1620 234",
    opacity: 0.56, offset: 0.6, duration: 15_000,
  },
  {
    path: "M 140 651 C 455 658 684 625 865 543 C 978 492 1033 448 1139 413 C 1275 368 1449 280 1620 286",
    opacity: 0.43, offset: 0, duration: 14_000,
  },
];

export function GoldBraid() {
  const canvas = useRef<HTMLCanvasElement>(null);
  const elapsed = useRef(2_700);
  const [paused, setPaused] = useState(false);

  useEffect(() => {
    const element = canvas.current;
    const context = element?.getContext("2d");
    if (!element || !context) return;

    const motion = window.matchMedia("(prefers-reduced-motion: reduce)");
    const strokes = lanes.map((lane) => ({ ...lane, path: new Path2D(lane.path) }));
    let frame = 0;
    let lastDraw: number | undefined;
    let visible = true;
    let lineColor = "";
    let highlightColor = "";
    let base: CanvasGradient;

    const paintGlow = (x: number, y: number, radius: number, opacity: number) => {
      const glow = context.createRadialGradient(x, y, 0, x, y, radius);
      glow.addColorStop(0, lineColor);
      glow.addColorStop(1, "transparent");
      context.globalAlpha = opacity;
      context.fillStyle = glow;
      context.fillRect(x - radius, y - radius, radius * 2, radius * 2);
    };

    const draw = () => {
      context.clearRect(0, 0, width, height);
      context.lineCap = "round";
      paintGlow(1135, 424, 87, 0.17);
      paintGlow(1067, 483, 184, 0.08);

      for (const stroke of strokes) {
        context.globalAlpha = stroke.opacity;
        context.lineWidth = 1.15;
        context.strokeStyle = base;
        context.stroke(stroke.path);

        const head = ((elapsed.current / stroke.duration + stroke.offset) % 1) * (width + 160);
        const flow = context.createLinearGradient(head - 100, 0, head + 22, 0);
        flow.addColorStop(0, "transparent");
        flow.addColorStop(0.68, lineColor);
        flow.addColorStop(0.85, highlightColor);
        flow.addColorStop(1, "transparent");
        context.globalAlpha = 0.96;
        context.lineWidth = 1.85;
        context.strokeStyle = flow;
        context.shadowColor = highlightColor;
        context.shadowBlur = 14;
        context.stroke(stroke.path);
        context.shadowBlur = 0;
      }

      context.globalAlpha = 1;
    };

    const resize = () => {
      const { clientWidth, clientHeight } = element;
      if (!clientWidth || !clientHeight) return;
      const ratio = Math.min(window.devicePixelRatio || 1, 2, Math.sqrt(maxCanvasPixels / (clientWidth * clientHeight)));
      element.width = Math.max(1, Math.round(clientWidth * ratio));
      element.height = Math.max(1, Math.round(clientHeight * ratio));
      context.setTransform(element.width / width, 0, 0, element.height / height, 0, 0);
      updateBase();
      draw();
    };

    const updateBase = () => {
      base = context.createLinearGradient(360, 0, width, 0);
      base.addColorStop(0, "transparent");
      base.addColorStop(0.36, lineColor);
      base.addColorStop(1, lineColor);
    };

    const themeChanged = () => {
      const colors = getComputedStyle(element);
      lineColor = colors.getPropertyValue("--braid-line").trim();
      highlightColor = colors.getPropertyValue("--braid-highlight").trim();
      updateBase();
      draw();
    };

    function tick(now: number) {
      if (lastDraw === undefined || now - lastDraw >= 32) {
        elapsed.current += lastDraw === undefined ? 0 : Math.min(now - lastDraw, 100);
        lastDraw = now;
        draw();
      }
      frame = requestAnimationFrame(tick);
    }

    function syncMotion() {
      cancelAnimationFrame(frame);
      lastDraw = undefined;
      if (!paused && !motion.matches && visible) frame = requestAnimationFrame(tick);
    }

    const bounds = new ResizeObserver(resize);
    const theme = new MutationObserver(themeChanged);
    const presence = new IntersectionObserver(([entry]) => {
      visible = entry.isIntersecting;
      syncMotion();
    });
    themeChanged();
    resize();
    bounds.observe(element);
    presence.observe(element);
    theme.observe(document.documentElement, { attributes: true, attributeFilter: ["class"] });
    motion.addEventListener("change", syncMotion);
    syncMotion();

    return () => {
      cancelAnimationFrame(frame);
      bounds.disconnect();
      presence.disconnect();
      theme.disconnect();
      motion.removeEventListener("change", syncMotion);
    };
  }, [paused]);

  return (
    <>
      <canvas ref={canvas} aria-hidden className={styles.braid} data-testid="gold-braid" />
      <Button
        variant="ghost"
        size="icon"
        className={styles.braidControl}
        onClick={() => setPaused((current) => !current)}
        aria-label={paused ? "Resume background animation" : "Pause background animation"}
      >
        {paused ? <Play aria-hidden /> : <Pause aria-hidden />}
      </Button>
    </>
  );
}
