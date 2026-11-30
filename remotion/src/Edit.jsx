import React from 'react';
import {AbsoluteFill, Audio, Img, OffthreadVideo, Sequence, interpolate, staticFile, useCurrentFrame, useVideoConfig} from 'remotion';

// 剪辑版：全景 / 特写两种景别、翻页硬切、镜头不死停、短句字幕、开场大字、章节小标题、片尾卡。
// 时间轴全部由 fabu/edit_build.py 算好传进来，这里只负责画。

const PAPER = '#f4eee2';
const INK = '#2b241d';
const SOFT = '#7a6b5a';
const ACCENT = '#c96a1b';
const SERIF = '"Noto Serif SC", "Source Han Serif SC", "Songti SC", serif';
const SANS = '"Noto Sans SC", "Source Han Sans SC", "PingFang SC", sans-serif';
const CLAMP = {extrapolateLeft: 'clamp', extrapolateRight: 'clamp'};

const easeIO = (x) => (x < 0.5 ? 4 * x * x * x : 1 - Math.pow(-2 * x + 2, 3) / 2);
const sineIO = (x) => -(Math.cos(Math.PI * x) - 1) / 2;
const outQuart = (x) => 1 - Math.pow(1 - Math.min(1, Math.max(0, x)), 4);
const quadIO = (x) => (x < 0.5 ? 2 * x * x : 1 - Math.pow(-2 * x + 2, 2) / 2);

// 镜头：cut 硬切、push 推拉（缓入缓出）、pan 平移、drift/hold 匀速
function camAt(keys, t) {
  if (t <= keys[0].t) return keys[0];
  for (let i = 0; i < keys.length - 1; i++) {
    const a = keys[i], b = keys[i + 1];
    if (t >= a.t && t < b.t) {
      if (b.e === 'cut') return a;
      const p = (t - a.t) / Math.max(1e-6, b.t - a.t);
      const q = b.e === 'push' ? easeIO(p) : b.e === 'pan' ? sineIO(p) : p;
      const L = (f) => a[f] + (b[f] - a[f]) * q;
      return {s: Math.exp(Math.log(a.s) + (Math.log(b.s) - Math.log(a.s)) * q), x: L('x'), y: L('y'), w: L('w'), h: L('h')};
    }
  }
  return keys[keys.length - 1];
}

// 鼠标：走一点弧线，不走匀速直线
function cursorAt(keys, t) {
  if (t <= keys[0].t) return keys[0];
  for (let i = 0; i < keys.length - 1; i++) {
    const a = keys[i], b = keys[i + 1];
    if (t >= a.t && t < b.t) {
      const p = quadIO((t - a.t) / Math.max(1e-6, b.t - a.t));
      const dx = b.x - a.x, dy = b.y - a.y;
      const d = Math.hypot(dx, dy);
      const bend = Math.sin(Math.PI * p) * Math.min(46, d * 0.09) * (i % 2 ? 1 : -1);
      const nx = d > 1 ? -dy / d : 0, ny = d > 1 ? dx / d : 0;
      return {x: a.x + dx * p + nx * bend, y: a.y + dy * p + ny * bend};
    }
  }
  return keys[keys.length - 1];
}

const Cursor = ({size}) => (
  <svg width={size} height={size * 1.25} viewBox="0 0 24 30" style={{filter: 'drop-shadow(0 3px 5px rgba(0,0,0,.35))', display: 'block'}}>
    <path d="M2 1.5 L2 24 L7.6 18.6 L11.6 28 L15.4 26.4 L11.5 17.2 L19.5 17.2 Z" fill="#1f1a15" stroke="#fff" strokeWidth="1.9" strokeLinejoin="round" />
  </svg>
);

// 一段录屏：几截操作连着放（中间的空等已经剪掉），放完停在最后一帧
const ClipFootage = ({slug, c, style}) => {
  const f = useCurrentFrame();
  if (f >= c.frames && c.hold) return <Img src={staticFile(`${slug}/${c.hold}`)} style={style} />;
  return <OffthreadVideo src={staticFile(`${slug}/rec.mp4`)} muted trimBefore={c.trim} playbackRate={c.rate} style={style} />;
};

const SegFootage = ({slug, sg, segFrom, segLen, style}) => (
  <>
    {sg.clips.map((c, j) => {
      const lf = Math.max(0, c.from - segFrom);
      const next = sg.clips[j + 1];
      const len = Math.max(1, (next ? next.from - segFrom : segLen) - lf);
      return (
        <Sequence key={j} from={lf} durationInFrames={len} layout="none">
          <ClipFootage slug={slug} c={c} style={style} />
        </Sequence>
      );
    })}
  </>
);

function hookLines(text) {
  const s = (text || '').replace(/[，。！？、：；,.!?:;]+$/, '');
  if (s.length <= 8) return [s];
  const m = s.match(/^(.{3,}?[，：、；,:;])(.{3,})$/);
  if (m) return [m[1].replace(/[，：、；,:;]$/, ''), m[2]];
  const mid = Math.ceil(s.length / 2);
  return [s.slice(0, mid), s.slice(mid)];
}

export const Edit = (props) => {
  const frame = useCurrentFrame();
  const {fps, durationInFrames} = useVideoConfig();
  const t = frame / fps;
  const {slug, segments} = props;
  if (!segments) return <AbsoluteFill style={{background: PAPER}} />;
  const {title, hook, outro, footer, viewport, k, bar, phone, stage, camera, cursor, clicks, keys, punches, captions, voice, intro, outroAt, bgm} = props;
  const [vw, vh] = viewport;
  const total = durationInFrames / fps;

  let si = segments.findIndex((s, i) => t >= s.start && (i === segments.length - 1 || t < segments[i + 1].start));
  if (si < 0) si = 0;
  const seg = segments[si];

  // ---- 开场、片尾的进出 ----
  const introOut = interpolate(t, [intro - 0.32, intro], [0, 1], CLAMP);           // 0=大字在场 1=已让位
  const bodyIn = outQuart((t - (intro - 0.1)) / 0.45);
  const outroP = interpolate(t, [outroAt, outroAt + 0.28], [0, 1], CLAMP);         // 1=正片退场
  const outroIn = outQuart((t - (outroAt + 0.3)) / 0.4);

  // ---- 镜头 ----
  const cam = camAt(camera, t);
  const cardW = cam.w, cardH = cam.h + bar;
  const cardLeft = stage.cx - cardW / 2, cardTop = stage.cy - cardH / 2;
  let punch = 1;
  for (const p of punches) if (t >= p && t < p + 8 / fps) punch = 1 + 0.03 * (1 - outQuart((t - p) / (8 / fps)));
  const bodyScale = (0.95 + 0.05 * bodyIn) * (1 - 0.03 * outroP) * punch;
  const bodyOpacity = Math.min(bodyIn, 1 - outroP);
  const bodyShift = (1 - bodyIn) * 70 - outroP * 24;

  // ---- 鼠标 ----
  const cur = cursorAt(cursor, t);
  let curVis = 0;
  for (const c of cursor) {
    const dt = t - c.t;
    curVis = Math.max(curVis, interpolate(dt, [-1.15, -0.9, 0.75, 1.0], [0, 1, 1, 0], CLAMP));
  }
  // 打字的时候把光标收起来，不压在字上
  for (const [a, b] of (props.typing || [])) curVis = Math.min(curVis, interpolate(t, [a - 0.05, a + 0.15, Math.max(b, a + 0.2), Math.max(b, a + 0.2) + 0.2], [1, 0, 0, 1], CLAMP));
  const press = clicks.some((c) => t - c >= -0.03 && t - c < 0.1);
  const ripples = clicks.map((c) => t - c).filter((d) => d >= 0 && d < 0.35);

  // ---- 字幕（整块硬现硬走，不带标点） ----
  let cap = null;
  for (let i = 0; i < captions.length; i++) {
    const c = captions[i];
    const nextStart = i + 1 < captions.length ? captions[i + 1].start : c.end + 0.35;
    if (t >= c.start - 0.03 && t < Math.min(nextStart - 0.03, c.end + 0.3)) cap = c;
  }
  const capLen = cap ? cap.parts.reduce((n, p) => n + [...p.t].reduce((u, ch) => u + (ch.charCodeAt(0) > 127 ? 1 : 0.56), 0), 0) : 0;
  const capSize = capLen > 15 ? Math.max(46, Math.floor(60 * 15 / capLen)) : 60;

  // ---- 背景音乐：有人说话就压低 ----
  let bgmVol = 0;
  if (bgm) {
    const merged = [];
    for (const [a, b] of voice) {
      if (merged.length && a - merged[merged.length - 1][1] < 1.3) merged[merged.length - 1][1] = b;
      else merged.push([a, b]);
    }
    let v = bgm.open;
    for (const [a, b] of merged) v = Math.min(v, interpolate(t, [a - 0.3, a, b, b + 0.5], [bgm.open, bgm.duck, bgm.duck, bgm.open], CLAMP));
    bgmVol = v * interpolate(t, [0, 0.35], [0, 1], CLAMP) * interpolate(t, [total - 1.3, total - 0.05], [1, 0], CLAMP);
  }

  const vstyle = {position: 'absolute', left: 0, top: 0, width: vw * k, height: vh * k, objectFit: 'fill'};
  const hl = hookLines(hook || title);
  const hookSize = Math.min(132, Math.floor(940 / Math.max(...hl.map((l) => [...l].reduce((u, ch) => u + (ch.charCodeAt(0) > 127 ? 1 : 0.56), 0)))));
  const slam = outQuart((t - 0.12) / 0.2);
  const keyNow = keys.filter((kk) => t - kk.t >= 0 && t - kk.t < 1.2);
  // 章节小标题只在换段时出现两秒多，不常驻（常驻就成了 PPT）
  const chipIn = Math.min(outQuart((t - seg.start - 0.05) / 0.3), interpolate(t - seg.start, [2.5, 2.9], [1, 0], CLAMP));

  return (
    <AbsoluteFill style={{background: PAPER}}>
      {/* 背景：当前这段录屏的虚化底，段与段之间淡入 */}
      {segments.map((sg, i) => {
        const op = i === 0 ? 1 : interpolate(t, [sg.start, sg.start + 0.4], [0, 1], CLAMP);
        if (op <= 0 || (i + 1 < segments.length && t > segments[i + 1].start + 0.5)) return null;
        return <Img key={i} src={staticFile(`${slug}/${sg.bgImg}`)} style={{position: 'absolute', left: -40, top: -40, width: 1160, height: 2000, opacity: op}} />;
      })}
      <Audio src={staticFile(`${slug}/narration.wav`)} />
      {bgm ? <Audio src={staticFile(`${slug}/${bgm.src}`)} loop volume={bgmVol} /> : null}

      {/* 顶部：片名退成小路标 + 分段进度 */}
      <div style={{position: 'absolute', left: 44, top: 126, width: 992, opacity: Math.min(introOut, 1 - outroP)}}>
        <div style={{fontFamily: SERIF, fontWeight: 700, fontSize: 38, color: INK, opacity: 0.82, letterSpacing: 1, whiteSpace: 'nowrap', overflow: 'hidden'}}>{title}</div>
        <div style={{display: 'flex', gap: 8, marginTop: 20}}>
          {segments.map((sg, i) => {
            const p = interpolate(t, [sg.start, i + 1 < segments.length ? segments[i + 1].start : outroAt], [0, 1], CLAMP);
            return (
              <div key={i} style={{flex: 1, height: 6, borderRadius: 3, background: 'rgba(43,36,29,.13)', overflow: 'hidden'}}>
                <div style={{width: `${p * 100}%`, height: '100%', background: ACCENT, borderRadius: 3}} />
              </div>
            );
          })}
        </div>
      </div>

      {/* 章节小标题：贴在卡片左上方 */}
      {seg.label ? (
        <div style={{position: 'absolute', left: 44, top: cardTop - 92 + bodyShift, display: 'flex', alignItems: 'center', gap: 18,
          opacity: Math.min(chipIn, bodyOpacity), transform: `translateY(${(1 - chipIn) * 14}px)`}}>
          <div style={{fontFamily: SANS, fontWeight: 700, fontSize: 32, color: '#fff', background: ACCENT, borderRadius: 12, padding: '4px 14px',
            fontVariantNumeric: 'tabular-nums'}}>{String(si + 1).padStart(2, '0')}</div>
          <div style={{fontFamily: SERIF, fontWeight: 900, fontSize: 52, color: INK, letterSpacing: 2}}>{seg.label}</div>
        </div>
      ) : null}

      {/* 卡片：录屏窗口 */}
      <div style={{position: 'absolute', left: cardLeft, top: cardTop + bodyShift, width: cardW, height: cardH, borderRadius: phone ? 44 : 22,
        overflow: 'hidden', background: '#fff', opacity: bodyOpacity, transform: `scale(${bodyScale})`,
        boxShadow: phone ? '0 0 0 9px #17130f, 0 12px 60px rgba(0,0,0,.26)' : '0 12px 60px rgba(0,0,0,.22)'}}>
        {bar ? (
          <div style={{position: 'absolute', left: 0, top: 0, width: cardW, height: bar, background: '#ebe4d8', borderBottom: '1px solid rgba(43,36,29,.10)',
            display: 'flex', alignItems: 'center'}}>
            <div style={{display: 'flex', gap: 9, marginLeft: 18}}>
              {['#d9a6a0', '#dcc79a', '#a9c7a4'].map((c) => <div key={c} style={{width: 13, height: 13, borderRadius: 7, background: c}} />)}
            </div>
            <div style={{position: 'absolute', left: cardW * 0.3, width: cardW * 0.4, height: 22, borderRadius: 11, background: 'rgba(43,36,29,.07)'}} />
          </div>
        ) : null}
        <div style={{position: 'absolute', left: 0, top: bar, width: cardW, height: cam.h, overflow: 'hidden', background: '#fff'}}>
          <div style={{position: 'absolute', left: 0, top: 0, width: vw * k, height: vh * k, transformOrigin: '0 0',
            transform: `translate(${cardW / 2 - cam.x * k * cam.s}px, ${cam.h / 2 - cam.y * k * cam.s}px) scale(${cam.s})`}}>
            {segments.map((sg, i) => {
              const from = Math.round(sg.start * fps);
              const to = i + 1 < segments.length ? Math.round(segments[i + 1].start * fps) : durationInFrames;
              return (
                <Sequence key={i} from={from} durationInFrames={Math.max(1, to - from)} layout="none">
                  <SegFootage slug={slug} sg={sg} segFrom={from} segLen={Math.max(1, to - from)} style={vstyle} />
                </Sequence>
              );
            })}
            {(props.spots || []).filter((sp) => t >= sp.t0 - 0.02 && t < sp.t1 + 0.14).map((sp, i) => {
              const a = outQuart((t - sp.t0) / 0.16);
              const op = Math.min(a, interpolate(t, [sp.t1, sp.t1 + 0.14], [1, 0], CLAMP));
              const pad = 10 / cam.s;
              const [bx, by, bw, bh] = sp.box;
              return <div key={i} style={{position: 'absolute', left: bx * k - pad, top: by * k - pad, width: bw * k + 2 * pad, height: bh * k + 2 * pad,
                borderRadius: 16 / cam.s, border: `${5 / cam.s}px solid rgba(201,106,27,${op})`, boxSizing: 'border-box',
                boxShadow: `0 0 0 ${3000 / cam.s}px rgba(36,27,18,${0.30 * op}), 0 0 ${18 / cam.s}px rgba(201,106,27,${0.45 * op})`,
                transform: `scale(${1.05 - 0.05 * a})`, transformOrigin: 'center'}} />;
            })}
            {ripples.map((d, i) => {
              const p = d / 0.35;
              const r = (20 + 62 * outQuart(p)) / cam.s;
              return <div key={i} style={{position: 'absolute', left: cur.x * k - r, top: cur.y * k - r, width: 2 * r, height: 2 * r, borderRadius: '50%',
                border: `${5 / cam.s}px solid rgba(201,106,27,${0.85 * (1 - p)})`, background: `rgba(201,106,27,${0.16 * (1 - p)})`, boxSizing: 'border-box'}} />;
            })}
            <div style={{position: 'absolute', left: cur.x * k, top: cur.y * k, opacity: curVis, transformOrigin: '0 0',
              transform: `scale(${(press ? 0.9 : 1) / cam.s}) translate(-5px, -3px)`}}>
              <Cursor size={58} />
            </div>
          </div>
          {(props.notes || []).filter((nt) => t >= nt.t0 - 0.02 && t < nt.t1 + 0.2).map((nt, i) => {
            const a = outQuart((t - nt.t0) / 0.22);
            const op = Math.min(a, interpolate(t, [nt.t1, nt.t1 + 0.2], [1, 0], CLAMP));
            const lines = nt.text.split(/[，,；;]\s*/).filter(Boolean).slice(0, 2);
            const longest = Math.max(...lines.map((l) => [...l].reduce((u, ch) => u + (ch.charCodeAt(0) > 127 ? 1 : 0.56), 0)));
            const fs = Math.min(78, Math.floor((cardW - 160) / Math.max(4, longest)));
            return (
              <React.Fragment key={i}>
                <div style={{position: 'absolute', inset: 0, background: `rgba(244,238,226,${0.88 * op})`}} />
                <div style={{position: 'absolute', left: 70, right: 70, top: cam.h / 2, opacity: op, textAlign: 'center',
                  transform: `translateY(calc(-50% + ${(1 - a) * 26}px)) scale(${1 + 0.018 * Math.max(0, t - nt.t0)})`}}>
                  <div style={{width: 72, height: 9, borderRadius: 5, background: ACCENT, margin: '0 auto 34px'}} />
                  {lines.map((l, q) => (
                    <div key={q} style={{fontFamily: SERIF, fontWeight: 900, fontSize: fs, lineHeight: 1.32, color: INK, letterSpacing: 2}}>{l}</div>
                  ))}
                </div>
              </React.Fragment>
            );
          })}
          {keyNow.map((kk, i) => {
            const s = outQuart((t - kk.t) / 0.2);
            const out = interpolate(t - kk.t, [0.95, 1.2], [1, 0], CLAMP);
            return (
              <div key={i} style={{position: 'absolute', left: cardW / 2 - 70, bottom: 30, width: 140, height: 84, borderRadius: 18,
                background: 'rgba(255,252,245,.95)', boxShadow: '0 6px 0 #c9b9a3', display: 'flex', alignItems: 'center', justifyContent: 'center',
                fontFamily: SANS, fontWeight: 700, fontSize: kk.label.length > 1 ? 40 : 54, color: INK,
                transform: `scale(${0.7 + 0.3 * s})`, opacity: Math.min(s, out)}}>{kk.label}</div>
            );
          })}
        </div>
      </div>

      {/* 字幕 */}
      {cap && outroP < 0.5 && t > intro - 0.4 ? (
        <div style={{position: 'absolute', left: 54, width: 972, top: stage.capY || 1446, textAlign: 'center', fontFamily: SANS, fontWeight: 700,
          fontSize: capSize, lineHeight: 1.3, color: INK, WebkitTextStroke: `${Math.round(capSize * 0.2)}px #fbf7ee`, paintOrder: 'stroke fill',
          whiteSpace: 'nowrap', letterSpacing: 1}}>
          {cap.parts.map((p, i) => <span key={i} style={p.k ? {color: ACCENT, fontWeight: 900} : null}>{p.t}</span>)}
        </div>
      ) : null}

      {/* 开场大字 */}
      {introOut < 1 ? (
        <div style={{position: 'absolute', left: 0, top: 560, width: 1080, textAlign: 'center', opacity: 1 - introOut,
          transform: `translateY(${-introOut * 46}px) scale(${(1 - 0.05 * introOut) * (1 + 0.016 * t)})`}}>
          <div style={{fontFamily: SANS, fontWeight: 600, fontSize: 42, color: SOFT, letterSpacing: 3, opacity: interpolate(t, [0.02, 0.2], [0, 1], CLAMP)}}>{title}</div>
          <div style={{width: 76, height: 7, borderRadius: 4, background: ACCENT, margin: '30px auto 44px', transform: `scaleX(${outQuart((t - 0.06) / 0.3)})`}} />
          {hl.map((l, i) => {
            const p = outQuart((t - 0.12 - i * 0.1) / 0.22);
            return <div key={i} style={{fontFamily: SERIF, fontWeight: 900, fontSize: hookSize, lineHeight: 1.22, color: i === hl.length - 1 && hl.length > 1 ? ACCENT : INK,
              letterSpacing: 2, opacity: p, transform: `scale(${1.08 - 0.08 * p})`}}>{l}</div>;
          })}
        </div>
      ) : null}

      {/* 片尾卡 */}
      {outroP > 0 ? (
        <div style={{position: 'absolute', left: 0, top: 640, width: 1080, textAlign: 'center', opacity: outroIn, transform: `translateY(${(1 - outroIn) * 30}px)`}}>
          <div style={{fontFamily: SERIF, fontWeight: 900, fontSize: Math.min(104, Math.floor(900 / Math.max(4, [...title].reduce((u, ch) => u + (ch.charCodeAt(0) > 127 ? 1 : 0.56), 0)))), color: INK, letterSpacing: 3}}>{title}</div>
          <div style={{width: 76, height: 7, borderRadius: 4, background: ACCENT, margin: '34px auto 38px'}} />
          {outro ? <div style={{fontFamily: SANS, fontWeight: 600, fontSize: 48, color: INK, opacity: 0.86}}>{outro}</div> : null}
          {footer ? <div style={{fontFamily: SANS, fontWeight: 400, fontSize: 30, color: SOFT, marginTop: 30}}>{footer}</div> : null}
        </div>
      ) : null}
    </AbsoluteFill>
  );
};
