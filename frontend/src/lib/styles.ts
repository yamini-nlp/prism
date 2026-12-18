import clsx from "clsx";

type ClassValue = Parameters<typeof clsx>[0];

export const C = {
  bg:        "var(--bg-base)",
  surface:   "var(--bg-surface)",
  text:      "var(--text-primary)",
  textSec:   "var(--text-secondary)",
  textMuted: "var(--text-muted)",
  border:    "var(--border)",
  borderMid: "var(--border-strong)",
  accent:    "var(--accent)",
  accentBg:  "var(--accent-light)",
  green:     "var(--accent-green)",
  greenBg:   "var(--accent-green-light)",
  orange:    "var(--accent-orange)",
  orangeBg:  "var(--accent-orange-light)",
  red:       "var(--accent-red)",
  redBg:     "var(--accent-red-light)",
  black:     "var(--text-primary)",
};

export const S = {
  btnPrimary: {
    display: "inline-flex" as const,
    alignItems: "center" as const,
    gap: 7,
    padding: "11px 22px",
    background: "var(--text-primary)",
    color: "var(--bg-surface)",
    border: "none",
    borderRadius: 11,
    fontSize: 13.5,
    fontWeight: 600,
    fontFamily: "inherit",
    cursor: "pointer",
    textDecoration: "none",
    transition: "opacity 0.18s",
    whiteSpace: "nowrap" as const,
  },
  btnPrimaryDisabled: {
    display: "inline-flex" as const,
    alignItems: "center" as const,
    gap: 7,
    padding: "11px 22px",
    background: "var(--text-primary)",
    color: "var(--bg-surface)",
    border: "none",
    borderRadius: 11,
    fontSize: 13.5,
    fontWeight: 600,
    fontFamily: "inherit",
    cursor: "not-allowed",
    opacity: 0.45,
    whiteSpace: "nowrap" as const,
  },
  btnSecondary: {
    display: "inline-flex" as const,
    alignItems: "center" as const,
    gap: 7,
    padding: "10px 20px",
    background: "var(--bg-surface)",
    color: "var(--text-primary)",
    border: "1.5px solid var(--border-strong)",
    borderRadius: 11,
    fontSize: 13.5,
    fontWeight: 500,
    fontFamily: "inherit",
    cursor: "pointer",
    textDecoration: "none",
    whiteSpace: "nowrap" as const,
  },
  btnGhost: {
    display: "inline-flex" as const,
    alignItems: "center" as const,
    gap: 6,
    padding: "7px 14px",
    background: "var(--accent-light)",
    color: "var(--accent)",
    border: "none",
    borderRadius: 8,
    fontSize: 12,
    fontWeight: 600,
    fontFamily: "inherit",
    cursor: "pointer",
  },

  input: {
    width: "100%",
    background: "var(--bg-surface)",
    border: "1.5px solid var(--border-strong)",
    borderRadius: 11,
    padding: "12px 15px",
    fontSize: 14,
    color: "var(--text-primary)",
    fontFamily: "inherit",
    outline: "none",
    transition: "border-color 0.18s",
  },
  textarea: {
    width: "100%",
    background: "var(--bg-surface)",
    border: "1.5px solid var(--border-strong)",
    borderRadius: 11,
    padding: "12px 15px",
    fontSize: 14,
    color: "var(--text-primary)",
    fontFamily: "inherit",
    outline: "none",
    resize: "vertical" as const,
    lineHeight: 1.65,
    minHeight: 180,
    transition: "border-color 0.18s",
  },

  card: {
    background: "var(--bg-surface)",
    border: "1px solid var(--border)",
    borderRadius: 16,
    boxShadow: "var(--shadow-sm)",
    overflow: "hidden",
  },

  tagIndigo:  { display:"inline-flex" as const, alignItems:"center" as const, padding:"3px 10px", borderRadius:99, fontSize:10.5, fontWeight:700, letterSpacing:"0.06em", textTransform:"uppercase" as const, background:"var(--accent-light)", color:"var(--accent)" },
  tagGreen:   { display:"inline-flex" as const, alignItems:"center" as const, padding:"3px 10px", borderRadius:99, fontSize:10.5, fontWeight:700, letterSpacing:"0.06em", textTransform:"uppercase" as const, background:"var(--accent-green-light)", color:"var(--accent-green)" },
  tagOrange:  { display:"inline-flex" as const, alignItems:"center" as const, padding:"3px 10px", borderRadius:99, fontSize:10.5, fontWeight:700, letterSpacing:"0.06em", textTransform:"uppercase" as const, background:"var(--accent-orange-light)", color:"var(--accent-orange)" },
  tagRed:     { display:"inline-flex" as const, alignItems:"center" as const, padding:"3px 10px", borderRadius:99, fontSize:10.5, fontWeight:700, letterSpacing:"0.06em", textTransform:"uppercase" as const, background:"var(--accent-red-light)", color:"var(--accent-red)" },
  tagNeutral: { display:"inline-flex" as const, alignItems:"center" as const, padding:"3px 10px", borderRadius:99, fontSize:10.5, fontWeight:700, letterSpacing:"0.06em", textTransform:"uppercase" as const, background:"var(--border)", color:"var(--text-secondary)" },

  heading: {
    fontFamily: "'DM Serif Display', Georgia, serif",
    color: "var(--text-primary)",
    letterSpacing: "-0.022em",
    lineHeight: 1.1,
  },
  label: {
    fontSize: 10.5,
    fontWeight: 700,
    letterSpacing: "0.08em",
    textTransform: "uppercase" as const,
    color: "var(--text-muted)",
  },

  cbarWrap: { height:5, borderRadius:99, background:"var(--border)", overflow:"hidden" as const },
  cbarFill: { height:"100%", borderRadius:99, background:"linear-gradient(90deg,var(--accent),#818cf8)", transition:"width 0.7s cubic-bezier(.34,1.56,.64,1)" },

  divider: { height:1, background:"var(--border)", width:"100%" },
};

export type ButtonVariant = "primary" | "secondary" | "ghost" | "danger";
export type ButtonSize = "sm" | "md" | "lg";

const buttonBase =
  "inline-flex items-center justify-center gap-2 whitespace-nowrap rounded-md font-semibold transition-opacity focus-visible:outline-none focus-visible:shadow-focus disabled:cursor-not-allowed disabled:opacity-45";

const buttonVariantClasses: Record<ButtonVariant, string> = {
  primary: "bg-neutral-900 text-neutral-0 hover:opacity-90",
  secondary: "border border-neutral-300 bg-neutral-0 text-neutral-900 hover:bg-neutral-100",
  ghost: "bg-transparent text-brand-600 hover:bg-brand-50",
  danger: "bg-danger-600 text-neutral-0 hover:opacity-90",
};

const buttonSizeClasses: Record<ButtonSize, string> = {
  sm: "px-3 py-1.5 text-xs",
  md: "px-5 py-2.5 text-sm",
  lg: "px-6 py-3 text-base",
};

export function buttonVariants(options: { variant?: ButtonVariant; size?: ButtonSize; className?: ClassValue } = {}): string {
  const { variant = "primary", size = "md", className } = options;
  return clsx(buttonBase, buttonVariantClasses[variant], buttonSizeClasses[size], className);
}

export type CardVariant = "flat" | "elevated" | "outlined";

const cardVariantClasses: Record<CardVariant, string> = {
  flat: "border border-neutral-200 bg-neutral-0 shadow-sm",
  elevated: "border border-neutral-200 bg-neutral-0 shadow-md",
  outlined: "border border-neutral-300 bg-transparent",
};

export function cardVariants(options: { variant?: CardVariant; padding?: boolean; interactive?: boolean; className?: ClassValue } = {}): string {
  const { variant = "flat", padding = true, interactive = false, className } = options;
  return clsx(
    "overflow-hidden rounded-lg",
    cardVariantClasses[variant],
    padding && "p-5",
    interactive && "cursor-pointer transition-shadow hover:shadow-md",
    className
  );
}

export type InputState = "default" | "invalid" | "disabled";

const inputStateClasses: Record<InputState, string> = {
  default: "border-neutral-300 focus:border-brand-500",
  invalid: "border-danger-600 focus:border-danger-600",
  disabled: "cursor-not-allowed border-neutral-200 opacity-60",
};

export function inputVariants(options: { state?: InputState; className?: ClassValue } = {}): string {
  const { state = "default", className } = options;
  return clsx(
    "w-full rounded-md border-[1.5px] bg-neutral-0 px-4 py-3 text-sm text-neutral-900 outline-none transition-colors focus:shadow-focus",
    inputStateClasses[state],
    className
  );
}

export type BadgeTone = "neutral" | "brand" | "success" | "warning" | "danger";

const badgeToneClasses: Record<BadgeTone, string> = {
  neutral: "bg-neutral-100 text-neutral-600",
  brand: "bg-brand-50 text-brand-600",
  success: "bg-success-50 text-success-600",
  warning: "bg-accent-50 text-accent-600",
  danger: "bg-danger-50 text-danger-600",
};

export function badgeVariants(options: { tone?: BadgeTone; className?: ClassValue } = {}): string {
  const { tone = "neutral", className } = options;
  return clsx(
    "inline-flex items-center rounded-full px-2.5 py-0.5 text-[10.5px] font-bold uppercase tracking-wider",
    badgeToneClasses[tone],
    className
  );
}
