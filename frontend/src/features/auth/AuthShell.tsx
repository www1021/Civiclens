import React from "react";
import { ShieldCheck } from "lucide-react";
import type { SoftwareInfo } from "../../shared/types";
import "./auth-shell.css";

type SnowFlake = {
  x: number;
  y: number;
  r: number;
  a: number;
  z: number;
  vy: number;
  sway: number;
  freq: number;
  phase: number;
  /** 贴镜头的一片：更大、更虚、下落更快，纵向也拉得更长 */
  near?: boolean;
};

export type AuthCap = { index: string; label: string };

/**
 * 门面层外壳：登录 / 申请账号 / 查询进度 / 首次改密共用。
 *
 * 设计边界（见 DESIGN.md「门面层例外」）：只有这一层允许深色、玻璃拟态、
 * 背景视频与循环氛围动画；工作台其余部分继续沿用浅色精密控制台约束。
 *
 * 这里只负责视觉与背景动效，不放任何鉴权逻辑。表单 JSX 与状态机留在各页面里，
 * 因此三种模式与强制改密的业务行为与换肤前完全一致。
 */
export function AuthShell({
  software,
  eyebrow,
  title,
  enSub,
  caps,
  cardKicker,
  children,
}: {
  software: SoftwareInfo | null;
  eyebrow: string;
  title: React.ReactNode;
  enSub: string;
  caps: AuthCap[];
  cardKicker: string;
  children: React.ReactNode;
}) {
  const videoRef = React.useRef<HTMLVideoElement>(null);
  const posterRef = React.useRef<HTMLImageElement>(null);
  const canvasRef = React.useRef<HTMLCanvasElement>(null);

  React.useEffect(() => {
    const reduce = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    const small = window.matchMedia("(max-width: 760px)").matches;
    const root = document.documentElement;
    const video = videoRef.current;
    const poster = posterRef.current;
    const canvas = canvasRef.current;
    const ctx = reduce || !canvas ? null : canvas.getContext("2d");
    const dpr = Math.min(window.devicePixelRatio || 1, 2);

    let raf = 0;
    let running = false;
    let tx = 0;
    let ty = 0;
    let cx = 0;
    let cy = 0;
    let flakes: SnowFlake[] = [];

    // 移动端与减少动效时不下载 4.1MB 视频，退回同款静态光流图
    let onCanPlay: (() => void) | null = null;
    let onVideoError: (() => void) | null = null;
    if (video && !reduce && !small) {
      onCanPlay = () => {
        video.classList.add("is-ready");
        poster?.classList.add("is-hidden");
        void video.play().catch(() => {});
      };
      onVideoError = () => {
        video.style.display = "none";
      };
      video.addEventListener("canplay", onCanPlay, { once: true });
      video.addEventListener("error", onVideoError, { once: true });
      video.src = "/auth-assets/hero.mp4";
      video.load();
    } else if (video) {
      video.style.display = "none";
    }

    // 雪花用预渲染的柔边光斑（一次生成、之后只 drawImage）：比每帧 createRadialGradient
    // 便宜得多，也比纯圆更像"雪"——纯圆看着像星点。
    const SPRITE_SIZE = 64;
    function makeSnowSprite(): HTMLCanvasElement | null {
      const layer = document.createElement("canvas");
      layer.width = SPRITE_SIZE;
      layer.height = SPRITE_SIZE;
      const g = layer.getContext("2d");
      if (!g) return null;
      const half = SPRITE_SIZE / 2;
      const grad = g.createRadialGradient(half, half, 0, half, half, half);
      grad.addColorStop(0, "rgba(255, 255, 255, 1)");
      grad.addColorStop(0.3, "rgba(240, 247, 255, .88)");
      grad.addColorStop(0.62, "rgba(228, 241, 255, .3)");
      grad.addColorStop(1, "rgba(222, 238, 255, 0)");
      g.fillStyle = grad;
      g.beginPath();
      g.arc(half, half, half, 0, Math.PI * 2);
      g.fill();
      return layer;
    }
    const snowSprite = makeSnowSprite();

    function seedSnow() {
      if (!ctx || !canvas) return;
      canvas.width = Math.floor(window.innerWidth * dpr);
      canvas.height = Math.floor(window.innerHeight * dpr);
      const count = Math.min(240, Math.round((window.innerWidth * window.innerHeight) / 6200));
      flakes = [];
      for (let i = 0; i < count; i += 1) {
        // z 是"远近"：近的片大、快、亮，远的片小、慢、淡——这是雪有层次的关键
        const z = Math.random() * 0.75 + 0.25;
        flakes.push({
          x: Math.random() * window.innerWidth,
          // 初始随机铺满整屏，避免首帧所有人一起从顶上落下
          y: Math.random() * window.innerHeight,
          // pow 让"中等偏小"的片占多数，偶尔出现一片大的——真实雪景就是这种比例
          r: (Math.pow(Math.random(), 1.6) * 2.1 + 0.9) * z,
          a: (Math.random() * 0.26 + 0.3) * (0.55 + z * 0.45),
          z,
          vy: Math.random() * 0.46 + 0.18,
          sway: Math.random() * 30 + 6,
          freq: Math.random() * 0.6 + 0.3,
          phase: Math.random() * Math.PI * 2,
        });
      }

      // 贴近镜头的几片大雪：大、虚、快——"在下雪"最强的信号，比一堆小点更有效
      for (let i = 0; i < 5; i += 1) {
        flakes.push({
          x: Math.random() * window.innerWidth,
          y: Math.random() * window.innerHeight,
          r: Math.random() * 5 + 7,
          a: Math.random() * 0.05 + 0.07,
          z: 1,
          vy: Math.random() * 0.9 + 1.2,
          sway: Math.random() * 50 + 26,
          freq: Math.random() * 0.4 + 0.2,
          phase: Math.random() * Math.PI * 2,
          near: true,
        });
      }
    }

    function drawSnow(t: number) {
      if (!ctx) return;
      const w = window.innerWidth;
      const h = window.innerHeight;
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
      ctx.clearRect(0, 0, w, h);
      // 缓缓变化的侧风：让雪整体斜着飘，而不是直上直下
      const wind = Math.sin(t / 8000) * 0.14;
      for (const f of flakes) {
        // 下落速度按帧算（60fps 下的像素数），再乘远近系数
        f.y += f.vy * f.z;
        f.x += wind * f.z;
        if (f.y > h + 12) {
          f.y = -12;
          f.x = Math.random() * w;
        }
        if (f.x < -12) f.x = w + 12;
        else if (f.x > w + 12) f.x = -12;

        const drift = Math.sin(t / 900 * f.freq + f.phase) * f.sway;
        const px = f.x + drift + cx * 14 * f.z;
        const d = f.r * 4.4;

        if (snowSprite) {
          ctx.globalAlpha = f.a;
          // 纵向略拉长一点，暗示下落方向；贴镜头的那几片拉得更长
          const stretch = f.near ? 1.5 : 1.16;
          ctx.drawImage(snowSprite, px - d / 2, f.y - d * 0.55, d, d * stretch);
        } else {
          ctx.globalAlpha = f.a;
          ctx.fillStyle = "#eaf4ff";
          ctx.beginPath();
          ctx.arc(px, f.y, f.r, 0, Math.PI * 2);
          ctx.fill();
        }
      }
      ctx.globalAlpha = 1;
    }

    function loop(t: number) {
      if (!running) return;
      cx += (tx - cx) * 0.09;
      cy += (ty - cy) * 0.09;
      root.style.setProperty("--auth-mx", cx.toFixed(3));
      root.style.setProperty("--auth-my", cy.toFixed(3));
      root.style.setProperty("--auth-px", `${((cx + 1) * 50).toFixed(1)}%`);
      root.style.setProperty("--auth-py", `${((cy + 1) * 50).toFixed(1)}%`);
      drawSnow(t);
      raf = requestAnimationFrame(loop);
    }

    function start() {
      if (reduce || running || !ctx) return;
      running = true;
      raf = requestAnimationFrame(loop);
    }

    function stop() {
      running = false;
      if (raf) cancelAnimationFrame(raf);
      raf = 0;
    }

    function onPointer(event: PointerEvent) {
      tx = (event.clientX / window.innerWidth - 0.5) * 2;
      ty = (event.clientY / window.innerHeight - 0.5) * 2;
    }

    function onVisibility() {
      if (document.hidden) stop();
      else start();
    }

    if (!reduce && ctx) {
      seedSnow();
      start();
      window.addEventListener("pointermove", onPointer, { passive: true });
      window.addEventListener("resize", seedSnow);
      document.addEventListener("visibilitychange", onVisibility);
    }

    return () => {
      stop();
      window.removeEventListener("pointermove", onPointer);
      window.removeEventListener("resize", seedSnow);
      document.removeEventListener("visibilitychange", onVisibility);
      if (video) {
        if (onCanPlay) video.removeEventListener("canplay", onCanPlay);
        if (onVideoError) video.removeEventListener("error", onVideoError);
        video.pause();
        video.removeAttribute("src");
        video.load();
      }
      root.style.removeProperty("--auth-mx");
      root.style.removeProperty("--auth-my");
      root.style.removeProperty("--auth-px");
      root.style.removeProperty("--auth-py");
    };
  }, []);

  return (
    <div className="auth-shell">
      <div className="auth-bg" aria-hidden="true">
        <div className="auth-parallax">
          <img ref={posterRef} className="auth-poster" src="/auth-assets/poster.jpg" alt="" />
          <video
            ref={videoRef}
            className="auth-video"
            muted
            loop
            playsInline
            preload="none"
            poster="/auth-assets/poster.jpg"
          />
        </div>
        {/* 保留极弱的冷光只为了让背景不死黑；原来的两条扫光已移除——太亮会抢走雪。 */}
        <div className="auth-glow a" />
        <div className="auth-glow b" />
        <div className="auth-glow c" />
        <div className="auth-grid" />
        <div className="auth-grain" />
        <div className="auth-wash" />
        <div className="auth-vignette" />
        <div className="auth-haze" />
        <canvas ref={canvasRef} className="auth-snow" />
      </div>

      <div className="auth-stage">
        <header className="auth-topbar">
          <div className="auth-brand">
            <span className="auth-brand-mark">
              <ShieldCheck size={19} />
            </span>
            <span className="auth-brand-text">
              <b>{software?.short_name ?? "材料审查与复核平台"}</b>
              <i>CITY GOVERNANCE · INTELLIGENT REVIEW</i>
            </span>
          </div>
        </header>

        <main className="auth-hero">
          <section className="auth-copy">
            <div className="auth-eyebrow">
              <span className="auth-eyebrow-bar" />
              <span>{eyebrow}</span>
            </div>
            <h1 className="auth-display">{title}</h1>
            <p className="auth-en">{enSub}</p>
            <ul className="auth-caps">
              {caps.map((cap) => (
                <li key={cap.index}>
                  <span>{cap.index}</span>
                  {cap.label}
                </li>
              ))}
            </ul>
          </section>

          <section className="auth-access">
            <div className="auth-glass">
              <div className="auth-streak" />
              <div className="auth-card-inner">
                <span className="auth-kicker">
                  <i className="auth-dot" />
                  {cardKicker}
                </span>
                {children}
              </div>
            </div>
          </section>
        </main>
      </div>
    </div>
  );
}
