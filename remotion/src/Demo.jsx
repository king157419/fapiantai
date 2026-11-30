// 点击演示合成（照 CursorCam / demo-video-skill 的公开样式）：窗口放在背景上，镜头按 plan.py 算好的逐帧数据推拉，
// 鼠标和点击波纹重画，步骤标题少而短，跳过的等待处放一个小提示条，结尾一张字卡。
import React from 'react';
import {AbsoluteFill, OffthreadVideo, Sequence, interpolate, staticFile, useCurrentFrame} from 'remotion';

const SANS = '"Noto Sans SC", "Source Han Sans SC", sans-serif';
const SERIF = '"Noto Serif SC", "Source Han Serif SC", serif';
const INK = '#1f2a37';
const CLAMP = {extrapolateLeft: 'clamp', extrapolateRight: 'clamp'};
const BGS = {
  aurora: 'linear-gradient(135deg, #4f46e5 0%, #06b6d4 100%)',   // CursorCam 默认背景
  paper: 'linear-gradient(160deg, #f6f3ec 0%, #e6edf5 100%)',
};
const easeOut = (x) => 1 - Math.pow(1 - x, 3);

const Cursor = ({x, y, pressed, size}) => (
  <svg width={size} height={size * 1.4} viewBox="0 0 20 28"
       style={{position: 'absolute', left: x - size * 0.12, top: y - size * 0.06, transform: `scale(${pressed ? 0.86 : 1})`,
               transformOrigin: '12% 4%', filter: 'drop-shadow(0 2px 3px rgba(0,0,0,0.35))'}}>
    <path d="M1.5 1.5 L1.5 22.5 L7 17.5 L10.6 26 L14 24.5 L10.5 16.3 L18 16.3 Z" fill="#fff" stroke="#111" strokeWidth="1.6" strokeLinejoin="round" />
  </svg>
);

const Ripples = ({list, k}) => (list || []).map(([x, y, p], i) => {
  const r = 6 + 30 * easeOut(p);
  return <div key={i} style={{position: 'absolute', left: (x - r) * k, top: (y - r) * k, width: 2 * r * k, height: 2 * r * k, borderRadius: '50%',
    border: `${3 * k}px solid rgba(37, 99, 235, ${0.55 * (1 - p)})`, background: `rgba(37, 99, 235, ${0.12 * (1 - p)})`}} />;
});

const Page = ({slug, segs, vw, vh, k}) => (
  <div style={{position: 'absolute', left: 0, top: 0, width: vw * k, height: vh * k, overflow: 'hidden', background: '#fff'}}>
    {segs.map((s, i) => (
      <Sequence key={i} from={s.from} durationInFrames={s.dur} layout="none">
        <OffthreadVideo src={staticFile(`${slug}/rec.mp4`)} muted trimBefore={s.src} style={{width: vw * k, height: vh * k, display: 'block'}} />
      </Sequence>
    ))}
  </div>
);

const Bar = ({w, h}) => (
  <div style={{height: h, background: '#f1f3f6', borderBottom: '1px solid #dde2e8', display: 'flex', alignItems: 'center', padding: `0 ${h * 0.45}px`, gap: h * 0.22}}>
    {['#ff5f57', '#febc2e', '#28c840'].map((c) => <div key={c} style={{width: h * 0.3, height: h * 0.3, borderRadius: '50%', background: c}} />)}
    <div style={{marginLeft: h * 0.5, flex: 1, maxWidth: w * 0.42, height: h * 0.6, borderRadius: h * 0.3, background: '#fff', border: '1px solid #e2e6eb',
      display: 'flex', alignItems: 'center', justifyContent: 'center', fontFamily: SANS, fontSize: h * 0.32, color: '#6b7685'}}>BookSmith 教材协作</div>
  </div>
);

const Act = ({a, format, dark}) => {
  if (!a) return null;
  const [text, sub, age] = a;
  const ACT = 4.6;
  if (age > ACT) return null;
  const op = interpolate(age, [0, 0.35, ACT - 0.4, ACT], [0, 1, 1, 0], CLAMP);
  const dy = interpolate(age, [0, 0.45], [18, 0], {...CLAMP, easing: easeOut});
  if (format === 'vertical') return null;
  return (
    <div style={{position: 'absolute', left: 70, bottom: 64, opacity: op, transform: `translateY(${dy}px)`,
      background: dark ? 'rgba(15, 23, 42, 0.82)' : 'rgba(255, 255, 255, 0.94)', borderRadius: 18, padding: '18px 30px 20px',
      boxShadow: '0 10px 30px rgba(15, 23, 42, 0.18)', borderLeft: '6px solid #2563eb'}}>
      <div style={{fontFamily: SANS, fontWeight: 700, fontSize: 40, color: dark ? '#fff' : INK, letterSpacing: 1}}>{text}</div>
      {sub ? <div style={{fontFamily: SANS, fontWeight: 400, fontSize: 27, color: dark ? '#cbd5e1' : '#566173', marginTop: 6}}>{sub}</div> : null}
    </div>
  );
};

const VerticalText = ({a, subTop}) => {
  if (!a) return null;
  const [text, sub, age] = a;
  const op = interpolate(age, [0, 0.3], [0, 1], CLAMP);
  const dy = interpolate(age, [0, 0.4], [24, 0], {...CLAMP, easing: easeOut});
  return (
    <>
      <div style={{position: 'absolute', left: 60, right: 60, top: 170, textAlign: 'center', opacity: op, transform: `translateY(${dy}px)`,
        fontFamily: SERIF, fontWeight: 900, fontSize: 76, color: INK, letterSpacing: 3, lineHeight: 1.25}}>{text}</div>
      {sub ? <div style={{position: 'absolute', left: 80, right: 80, top: subTop || 1500, textAlign: 'center', opacity: op,
        fontFamily: SANS, fontWeight: 500, fontSize: 40, color: '#3b4656', lineHeight: 1.45}}>{sub}</div> : null}
    </>
  );
};

const Pill = ({pills, f}) => (pills || []).map((p, i) => {
  const age = (f - p.from) / 30;
  if (age < 0 || age > 2.2) return null;
  const op = interpolate(age, [0, 0.25, 1.9, 2.2], [0, 1, 1, 0], CLAMP);
  return <div key={i} style={{position: 'absolute', left: 0, right: 0, top: 70, display: 'flex', justifyContent: 'center', opacity: op}}>
    <div style={{background: 'rgba(15, 23, 42, 0.86)', color: '#fff', fontFamily: SANS, fontWeight: 600, fontSize: 34, padding: '12px 30px', borderRadius: 40}}>⏱ {p.label}</div>
  </div>;
});

const EndCard = ({text, age, format}) => {
  const lines = (text || '').split('｜');
  const op = interpolate(age, [0, 0.4], [0, 1], CLAMP);
  return (
    <AbsoluteFill style={{background: BGS.paper, alignItems: 'center', justifyContent: 'center', opacity: op}}>
      {lines.map((l, i) => (
        <div key={i} style={{fontFamily: i === 0 ? SERIF : SANS, fontWeight: i === 0 ? 900 : 500, fontSize: (format === 'vertical' ? 64 : 64) * (i === 0 ? 1 : 0.62),
          color: i === 0 ? INK : '#4a5566', marginTop: i === 0 ? 0 : 28, letterSpacing: 2,
          transform: `translateY(${interpolate(age, [0.1 * i, 0.5 + 0.1 * i], [16, 0], {...CLAMP, easing: easeOut})}px)`}}>{l}</div>
      ))}
    </AbsoluteFill>
  );
};

export const Demo = (p) => {
  const f = useCurrentFrame();
  const {slug, frames, segs, viewport, format, bg, captions, end, endFrames, width: W, height: H} = p;
  const [vw, vh] = viewport;
  const n = frames.length;
  if (f >= n) return <EndCard text={end} age={(f - n) / 30} format={format} />;
  const fr = frames[Math.min(f, n - 1)];
  const [cx, cy, z] = fr.c;
  const [mx, my, pressed] = fr.m;
  const dark = bg === 'aurora';

  if (format === 'vertical') {
    // 竖屏：上标题、中间大画面（镜头常驻放大并跟着鼠标）、下说明
    const k = W / vw;
    const AH = Math.round(W * (p.aspect || vh / vw));
    const top = 400;
    const cw = vw / z, ch = Math.min(vh, cw * (p.aspect || vh / vw));
    const left = cx - cw / 2, topc = cy - ch / 2;
    return (
      <AbsoluteFill style={{background: BGS[bg] || BGS.paper}}>
        <div style={{position: 'absolute', left: 0, top, width: W, height: AH, overflow: 'hidden', background: '#fff',
          boxShadow: '0 18px 50px rgba(15,23,42,0.18)'}}>
          <div style={{position: 'absolute', left: 0, top: 0, transformOrigin: '0 0', transform: `scale(${z}) translate(${-left * k}px, ${-topc * k}px)`}}>
            <Page slug={slug} segs={segs} vw={vw} vh={vh} k={k} />
            <Ripples list={fr.r} k={k} />
            <Cursor x={mx * k} y={my * k} pressed={pressed} size={22 * k} />
          </div>
        </div>
        {captions !== 'none' ? <VerticalText a={fr.a} subTop={top + AH + 60} /> : null}
        <Pill pills={p.pills} f={f} />
      </AbsoluteFill>
    );
  }

  // 横屏：整块舞台（背景 + 窗口）一起推拉，和 CursorCam / Screen Studio 一样
  const padX = W * 0.06, barH = 44;
  const availW = W - 2 * padX, availH = H - 2 * (H * 0.06) - barH;
  const k = Math.min(availW / vw, availH / vh);
  const winW = vw * k, winH = vh * k + barH;
  const wx = (W - winW) / 2, wy = (H - winH) / 2;
  const Px = wx + cx * k, Py = wy + barH + cy * k;
  const sw = W / z, sh = H / z;
  const L = Math.min(Math.max(Px - sw / 2, 0), W - sw);
  const T = Math.min(Math.max(Py - sh / 2, 0), H - sh);
  return (
    <AbsoluteFill style={{background: BGS[bg] || BGS.paper, overflow: 'hidden'}}>
      <div style={{position: 'absolute', left: 0, top: 0, width: W, height: H, transformOrigin: '0 0', transform: `scale(${z}) translate(${-L}px, ${-T}px)`}}>
        <div style={{position: 'absolute', left: wx, top: wy, width: winW, height: winH, borderRadius: 14, overflow: 'hidden',
          boxShadow: '0 30px 80px rgba(15, 23, 42, 0.30), 0 0 0 1px rgba(15,23,42,0.08)', background: '#fff'}}>
          <Bar w={winW} h={barH} />
          <div style={{position: 'relative', width: winW, height: vh * k}}>
            <Page slug={slug} segs={segs} vw={vw} vh={vh} k={k} />
            <Ripples list={fr.r} k={k} />
            <Cursor x={mx * k} y={my * k} pressed={pressed} size={22 * k} />
          </div>
        </div>
      </div>
      {captions !== 'none' ? <Act a={fr.a} format={format} dark={dark} /> : null}
      <Pill pills={p.pills} f={f} />
    </AbsoluteFill>
  );
};
