(function (global) {
  const MASCOT_STATE_TO_RIVE_INPUT = {
    sleeping: 0,
    waking: 1,
    idle: 2,
    listening: 3,
    thinking: 4,
    curious: 5,
    patient: 6,
    concerned: 7,
    impatient: 8,
    happy: 9,
    angry: 10,
    celebrating: 11,
    working: 12,
  };

  function getVisualSpec(state) {
    switch (state) {
      case "sleeping":
        return { glow: "#64748b", shell: "#2c313d", accent: "#94a3b8", browL: "M22 25 Q27 26 32 25", browR: "M48 25 Q53 26 58 25", eyes: "closed", mouth: "M36 45 Q40 47 44 45", badge: "Zzz", anim: "anim-sleep" };
      case "waking":
        return { glow: "#fbbf24", shell: "#2b3240", accent: "#fde68a", browL: "M22 22 Q27 19 32 22", browR: "M48 22 Q53 19 58 22", eyes: "half", mouth: "M36 45 Q40 48 44 45", badge: "✦", anim: "anim-float" };
      case "thinking":
        return { glow: "#38bdf8", shell: "#263344", accent: "#7dd3fc", browL: "M22 21 Q27 18 32 21", browR: "M48 23 Q53 22 58 21", eyes: "look-up", mouth: "M36 45 L44 44", badge: "⋯", anim: "anim-think" };
      case "curious":
        return { glow: "#fbbf24", shell: "#2d3442", accent: "#fcd34d", browL: "M22 21 Q27 17 32 21", browR: "M48 23 Q53 22 58 22", eyes: "wide", mouth: "M37 45 Q40 47 43 44", badge: "?", anim: "anim-float" };
      case "listening":
        return { glow: "#34d399", shell: "#253634", accent: "#6ee7b7", browL: "M22 22 Q27 19 32 22", browR: "M48 22 Q53 19 58 22", eyes: "wide", mouth: "M36 45 Q40 46 44 45", badge: "", anim: "anim-float" };
      case "working":
        return { glow: "#38bdf8", shell: "#243242", accent: "#38bdf8", browL: "M22 22 L32 23", browR: "M48 23 L58 22", eyes: "normal", mouth: "M36 45 Q40 46 44 45", badge: "⚡", anim: "anim-float" };
      case "patient":
        return { glow: "#fbbf24", shell: "#2f333d", accent: "#fcd34d", browL: "M22 23 Q27 21 32 23", browR: "M48 23 Q53 21 58 23", eyes: "normal", mouth: "M36 45 Q40 47 44 45", badge: "◷", anim: "anim-sleep" };
      case "concerned":
        return { glow: "#f59e0b", shell: "#392e25", accent: "#fbbf24", browL: "M22 24 L32 20", browR: "M48 20 L58 24", eyes: "normal", mouth: "M35 47 Q40 43 45 47", badge: "!", anim: "anim-float" };
      case "impatient":
        return { glow: "#f97316", shell: "#3d2a23", accent: "#fb923c", browL: "M22 21 L32 25", browR: "M48 25 L58 21", eyes: "normal", mouth: "M35 46 L45 46", badge: "!", anim: "anim-alert" };
      case "angry":
        return { glow: "#fb7185", shell: "#42232c", accent: "#fb7185", browL: "M21 19 L33 25", browR: "M47 25 L59 19", eyes: "narrow", mouth: "M34 48 Q40 42 46 48", badge: "‼", anim: "anim-alert" };
      case "happy":
        return { glow: "#34d399", shell: "#243934", accent: "#6ee7b7", browL: "M22 21 Q27 18 32 21", browR: "M48 21 Q53 18 58 21", eyes: "happy", mouth: "M34 43 Q40 50 46 43", badge: "", anim: "anim-float" };
      case "celebrating":
        return { glow: "#fbbf24", shell: "#2b3b34", accent: "#fde047", browL: "M22 19 Q27 16 32 19", browR: "M48 19 Q53 16 58 19", eyes: "happy", mouth: "M33 42 Q40 52 47 42", badge: "★", anim: "anim-celebrate" };
      default:
        return { glow: "#94a3b8", shell: "#282c36", accent: "#e2e8f0", browL: "M22 22 Q27 20 32 22", browR: "M48 22 Q53 20 58 22", eyes: "normal", mouth: "M35 45 Q40 48 45 45", badge: "", anim: "anim-sleep" };
    }
  }

  function renderPacteusMascot(container, state) {
    if (!container) return;
    const normState = Object.prototype.hasOwnProperty.call(MASCOT_STATE_TO_RIVE_INPUT, state) ? state : "idle";
    if (container.dataset.renderedState === normState) return;
    container.dataset.renderedState = normState;
    container.dataset.riveInput = String(MASCOT_STATE_TO_RIVE_INPUT[normState]);
    container.className = `mascot-shell ${getVisualSpec(normState).anim}`;

    const s = getVisualSpec(normState);
    let eyesMarkup = "";
    if (s.eyes === "closed") {
      eyesMarkup = `<path d="M25 34 Q29 37 33 34" stroke="${s.accent}" stroke-width="2.4" stroke-linecap="round" fill="none"/><path d="M47 34 Q51 37 55 34" stroke="${s.accent}" stroke-width="2.4" stroke-linecap="round" fill="none"/>`;
    } else if (s.eyes === "happy") {
      eyesMarkup = `<path d="M25 35 Q29 29 33 35" stroke="${s.accent}" stroke-width="2.6" stroke-linecap="round" fill="none"/><path d="M47 35 Q51 29 55 35" stroke="${s.accent}" stroke-width="2.6" stroke-linecap="round" fill="none"/>`;
    } else if (s.eyes === "half" || s.eyes === "narrow") {
      eyesMarkup = `<ellipse cx="29" cy="34" rx="4.1" ry="2.3" fill="${s.accent}"/><ellipse cx="51" cy="34" rx="4.1" ry="2.3" fill="${s.accent}"/>`;
    } else if (s.eyes === "look-up") {
      eyesMarkup = `<circle cx="29" cy="33" r="4.2" fill="${s.accent}"/><circle cx="51" cy="33" r="4.2" fill="${s.accent}"/><circle cx="30" cy="31.5" r="1.4" fill="#fff"/><circle cx="52" cy="31.5" r="1.4" fill="#fff"/>`;
    } else {
      const r = s.eyes === "wide" ? 4.8 : 4.1;
      eyesMarkup = `<circle cx="29" cy="34" r="${r}" fill="${s.accent}"/><circle cx="51" cy="34" r="${r}" fill="${s.accent}"/><circle cx="30.4" cy="32.6" r="1.4" fill="#fff"/><circle cx="52.4" cy="32.6" r="1.4" fill="#fff"/>`;
    }

    const badgeMarkup = s.badge
      ? `<g transform="translate(59, 6)"><circle cx="7" cy="7" r="7.5" fill="#18191e" stroke="${s.accent}" stroke-width="1.4"/><text x="7" y="10.2" text-anchor="middle" font-size="8.5" font-weight="700" fill="${s.accent}">${s.badge}</text></g>`
      : "";

    container.innerHTML = `
      <svg class="mascot-svg" viewBox="0 0 80 80" width="88" height="88">
        <defs>
          <radialGradient id="pm-aura" cx="50%" cy="45%" r="55%">
            <stop offset="0%" stop-color="${s.glow}" stop-opacity="0.42"/>
            <stop offset="100%" stop-color="${s.glow}" stop-opacity="0"/>
          </radialGradient>
        </defs>
        <circle cx="40" cy="40" r="38" fill="url(#pm-aura)"/>
        <line x1="40" y1="7" x2="40" y2="15" stroke="${s.accent}" stroke-width="2.5" stroke-linecap="round"/>
        <circle cx="40" cy="6" r="3.4" fill="${s.accent}"/>
        <rect x="8" y="31" width="6" height="16" rx="3" fill="${s.accent}" fill-opacity="0.75"/>
        <rect x="66" y="31" width="6" height="16" rx="3" fill="${s.accent}" fill-opacity="0.75"/>
        <rect x="13" y="14" width="54" height="52" rx="20" fill="${s.shell}" stroke="${s.accent}" stroke-opacity="0.65" stroke-width="2"/>
        <rect x="19" y="20" width="42" height="36" rx="14" fill="#14161b"/>
        <path d="${s.browL}" stroke="${s.accent}" stroke-width="2.2" stroke-linecap="round" fill="none"/>
        <path d="${s.browR}" stroke="${s.accent}" stroke-width="2.2" stroke-linecap="round" fill="none"/>
        ${eyesMarkup}
        <path d="${s.mouth}" stroke="${s.accent}" stroke-width="2.3" stroke-linecap="round" fill="none"/>
        ${badgeMarkup}
      </svg>
    `;
  }

  global.PacteusMascotController = {
    MASCOT_STATE_TO_RIVE_INPUT,
    renderPacteusMascot,
  };
})(window);
