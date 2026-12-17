import { useEffect, useState } from "react";
import type { ParisStatusResponse } from "../lib/api";

interface ParisWindowProps {
  status: ParisStatusResponse | null;
  loading: boolean;
  error: string | null;
  wakingUp?: boolean;
  onRetry: () => void;
}

const SCENE_STILLS = [
  {
    src: "/images/belleville-stairwell.jpeg",
    alt: "Gallery stairwell in Belleville",
    desktopCaption: "Belleville · Gallery Stairwell",
    mobileCaption: "Gallery Stairwell",
    desktopClass:
      "animate-float-slow absolute top-14 left-6 w-52 bg-surface-container/90 border border-outline-variant p-2 rounded-md shadow-2xl",
    desktopImgClass: "w-full h-64 object-cover rounded-sm",
  },
  {
    src: "/images/bistro-notebook.jpeg",
    alt: "Bistro table with French notebook and telephone",
    desktopCaption: "Rue des Pyrénées · Table 4",
    mobileCaption: "Bistro Table",
    desktopClass:
      "animate-float-reverse absolute top-20 right-6 w-56 bg-surface-container/90 border border-outline-variant p-2 rounded-md shadow-2xl",
    desktopImgClass: "w-full h-44 object-cover rounded-sm",
  },
  {
    src: "/images/pere-lachaise-dusk.jpeg",
    alt: "Cobblestone lane near Père Lachaise",
    desktopCaption: "Père Lachaise · Dusk",
    mobileCaption: "Père Lachaise",
    desktopClass:
      "animate-float-gentle absolute bottom-12 left-10 w-44 bg-surface-container/90 border border-outline-variant p-2 rounded-md shadow-2xl",
    desktopImgClass: "w-full h-52 object-cover rounded-sm",
  },
  {
    src: "/images/la-vie-devant-soi.jpeg",
    alt: "Open French novel on a wooden windowsill",
    desktopCaption: "La Vie devant soi · p. 112",
    mobileCaption: "La Vie devant soi",
    desktopClass:
      "animate-float-slow absolute bottom-14 right-10 w-48 bg-surface-container/90 border border-outline-variant p-2 rounded-md shadow-2xl",
    desktopImgClass: "w-full h-56 object-cover rounded-sm",
  },
];

function formatTickingClock(baseLocalTime: string, elapsedSeconds: number): string {
  const parts = baseLocalTime.split(":");
  const baseHour = Number.parseInt(parts[0] || "0", 10);
  const baseMin = Number.parseInt(parts[1] || "0", 10);
  if (Number.isNaN(baseHour) || Number.isNaN(baseMin)) {
    return baseLocalTime;
  }
  const totalSeconds = (baseHour * 3600 + baseMin * 60 + elapsedSeconds) % 86400;
  const hh = String(Math.floor(totalSeconds / 3600)).padStart(2, "0");
  const mm = String(Math.floor((totalSeconds % 3600) / 60)).padStart(2, "0");
  const ss = String(totalSeconds % 60).padStart(2, "0");
  return `${hh}:${mm}:${ss}`;
}

function getWeatherIcon(weather: string | null | undefined, timeOfDay: string): string {
  if (weather && /(rain|drizzle|shower|storm)/i.test(weather)) return "water_drop";
  if (weather && /(cloud|overcast|fog|mist)/i.test(weather)) return "cloud";
  if (timeOfDay === "night") return "nights_stay";
  if (timeOfDay === "blue_hour") return "wb_twilight";
  return "wb_sunny";
}

export function ParisWindow({ status, loading, error, wakingUp = false, onRetry }: ParisWindowProps) {
  const [elapsedSeconds, setElapsedSeconds] = useState(0);

  useEffect(() => {
    setElapsedSeconds(0);
    if (!status) return;
    const intervalId = window.setInterval(() => {
      setElapsedSeconds((prev) => prev + 1);
    }, 1000);
    return () => window.clearInterval(intervalId);
  }, [status?.local_time, status?.date]);

  if (loading && !status) {
    return (
      <section
        id="paris"
        aria-label="Paris Window"
        className="relative overflow-hidden border-b border-outline-variant/60 sky-blue_hour"
      >
        <div className="absolute inset-0 z-0">
          <img
            src="/images/paris-window-backdrop.jpeg"
            alt="View over Parisian rooftops in the 20e arrondissement"
            className="w-full h-full object-cover opacity-45"
          />
          <div className="paris-day-veil absolute inset-0" />
        </div>

        <div className="relative z-10 max-w-3xl mx-auto px-gutter-md sm:px-gutter-lg pt-12 pb-16 sm:pt-20 sm:pb-24">
          <div className="bg-surface-container/90 border border-outline-variant rounded-md p-gutter-lg sm:p-gutter-xl shadow-2xl flex flex-col gap-gutter-lg">
            <div className="flex flex-col gap-gutter-sm">
              <p className="font-label text-label-sm text-primary uppercase tracking-widest">
                Paris · 20e Arrondissement
              </p>
              <h1 className="font-display text-display-lg-mobile sm:text-display-lg text-on-surface text-balance">
                Call Marie Moreau in Paris
              </h1>
            </div>

            <div className="bg-surface-container-low border border-outline-variant rounded p-gutter-lg flex items-center gap-gutter-md">
              <span
                className="material-symbols-outlined text-[24px] text-primary animate-spin shrink-0"
                aria-hidden="true"
              >
                progress_activity
              </span>
              <div className="flex flex-col gap-1">
                <p className="font-title text-title-md text-on-surface">
                  {wakingUp ? "Waking Marie up…" : "Looking toward Père Lachaise…"}
                </p>
                <p className="font-body text-body-md text-on-surface-variant">
                  {wakingUp
                    ? "The Paris line is starting up—hang tight for a few seconds."
                    : "Checking Marie's current time, weather, and whereabouts in Paris."}
                </p>
              </div>
            </div>
          </div>
        </div>
      </section>
    );
  }

  if (error && !status) {
    return (
      <section
        id="paris"
        aria-label="Paris Window"
        className="relative overflow-hidden border-b border-outline-variant/60 sky-night"
      >
        <div className="absolute inset-0 z-0">
          <img
            src="/images/paris-window-backdrop.jpeg"
            alt="View over Parisian rooftops in the 20e arrondissement"
            className="w-full h-full object-cover opacity-35"
          />
          <div className="paris-day-veil absolute inset-0" />
        </div>

        <div className="relative z-10 max-w-3xl mx-auto px-gutter-md sm:px-gutter-lg pt-12 pb-16 sm:pt-20 sm:pb-24">
          <div className="bg-surface-container/90 border border-outline-variant rounded-md p-gutter-lg sm:p-gutter-xl shadow-2xl flex flex-col gap-gutter-lg">
            <div className="flex flex-col gap-gutter-sm">
              <p className="font-label text-label-sm text-primary uppercase tracking-widest">
                Paris · 20e Arrondissement
              </p>
              <h1 className="font-display text-display-lg-mobile sm:text-display-lg text-on-surface text-balance">
                Call Marie Moreau in Paris
              </h1>
            </div>

            <div
              className="bg-error-container/30 border border-error/50 rounded p-gutter-lg flex flex-col sm:flex-row sm:items-center justify-between gap-gutter-md"
              role="alert"
            >
              <div className="flex flex-col gap-1">
                <p className="font-title text-title-md text-error">Unable to reach Paris right now</p>
                <p className="font-body text-body-md text-on-surface-variant">{error}</p>
              </div>
              <button
                type="button"
                onClick={onRetry}
                className="inline-flex items-center justify-center gap-gutter-xs px-gutter-md py-2 rounded bg-primary text-on-primary font-label text-label-lg shrink-0 hover:bg-primary-container transition-colors duration-state-change"
              >
                <span className="material-symbols-outlined text-[18px]" aria-hidden="true">
                  refresh
                </span>
                <span>Try again</span>
              </button>
            </div>
          </div>
        </div>
      </section>
    );
  }

  if (!status) return null;

  const isRaining =
    typeof status.weather === "string" && /(rain|drizzle|shower)/i.test(status.weather);
  const skyClass = `sky-${status.time_of_day}`;
  const liveClock = formatTickingClock(status.local_time, elapsedSeconds);
  const weatherIcon = getWeatherIcon(status.weather, status.time_of_day);
  const weekdayShort = status.weekday ? status.weekday.slice(0, 3) : "";

  return (
    <section
      id="paris"
      aria-label="Paris Window"
      data-time-of-day={status.time_of_day}
      className={`relative overflow-hidden border-b border-outline-variant/60 ${skyClass} ${
        isRaining ? "is-raining" : ""
      }`}
    >
      {/* Full-bleed Parisian window world backdrop */}
      <div className="absolute inset-0 z-0">
        <img
          src="/images/paris-window-backdrop.jpeg"
          alt="View over Parisian rooftops in the 20e arrondissement"
          className="w-full h-full object-cover opacity-55"
        />
        <div className="paris-day-veil absolute inset-0" />
        {isRaining && <div className="rain-overlay absolute inset-0 pointer-events-none" />}
      </div>

      {/* Floating Real-World Scene Stills (Desktop Orbiting Depth) */}
      <div className="hidden xl:block pointer-events-none" aria-hidden="true">
        {SCENE_STILLS.map((still) => (
          <figure key={still.src} className={still.desktopClass}>
            <img src={still.src} alt={still.alt} className={still.desktopImgClass} />
            <figcaption className="pt-2 px-1 font-label text-label-sm text-on-surface-variant">
              {still.desktopCaption}
            </figcaption>
          </figure>
        ))}
      </div>

      {/* Central Widescreen Cinema Stage */}
      <div className="relative z-10 max-w-3xl mx-auto px-gutter-md sm:px-gutter-lg pt-12 pb-16 sm:pt-20 sm:pb-24 flex flex-col gap-gutter-lg">
        <div className="bg-surface-container/90 border border-outline-variant rounded-md p-gutter-lg sm:p-gutter-xl shadow-2xl flex flex-col gap-gutter-lg">
          {/* Eyebrow + H1 */}
          <div className="flex flex-col gap-gutter-sm">
            <p className="font-label text-label-sm text-primary uppercase tracking-widest">
              Paris · 20e Arrondissement
            </p>
            <h1 className="font-display text-display-lg-mobile sm:text-display-lg text-on-surface text-balance">
              Call Marie Moreau in Paris
            </h1>
          </div>

          {/* Live Paris Status Bar */}
          <div className="flex flex-col gap-gutter-md">
            <div className="flex flex-wrap items-center gap-gutter-sm bg-surface-container-low border border-outline-variant/80 rounded p-gutter-md">
              <span className="inline-flex items-center gap-1.5 px-3 py-1 rounded-full bg-secondary-container text-on-secondary-container font-label text-label-sm">
                <span aria-hidden="true">{status.presence_emoji}</span>
                <span>{status.presence_label}</span>
              </span>

              <div className="flex flex-wrap items-center gap-gutter-md ml-auto">
                <span className="font-mono text-mono-sm text-on-surface-variant tabular-nums">
                  {weekdayShort ? `${weekdayShort}, ` : ""}
                  {status.date}
                </span>
                <span className="font-mono text-mono-md text-primary tabular-nums">{liveClock}</span>
                <span className="inline-flex items-center gap-1 font-label text-label-sm text-tertiary">
                  <span className="material-symbols-outlined text-[16px]" aria-hidden="true">
                    {weatherIcon}
                  </span>
                  <span>
                    {status.temperature !== null ? `${Math.round(status.temperature)}°C` : ""}
                    {status.temperature !== null && status.weather ? ", " : ""}
                    {status.weather ?? "mild air"}
                  </span>
                </span>
              </div>
            </div>

            {/* Today's Micro-Event Quote + Currently Reading */}
            <blockquote className="border-l-2 border-primary pl-gutter-md flex flex-col gap-gutter-xs">
              <p className="font-headline italic text-headline-md text-on-surface text-pretty">
                “{status.micro_event}”
              </p>
              <footer className="inline-flex items-center gap-1.5 font-body text-body-md text-secondary">
                <span className="material-symbols-outlined text-[16px]" aria-hidden="true">
                  menu_book
                </span>
                <span>Currently reading: {status.book_progress}</span>
              </footer>
            </blockquote>
          </div>

          {/* Explainer & AI Disclosure + Primary Jump CTA */}
          <div className="flex flex-col gap-gutter-md pt-gutter-sm border-t border-outline-variant/60">
            <p className="font-body text-body-lg text-on-surface-variant text-pretty max-w-prose">
              She remembers you. Paris moves on. Marie is a fictional Parisian living on real Paris
              time—call her, practise French, give her advice on her life, and call back later to
              see what happened.
            </p>

            <div className="flex flex-wrap items-center justify-between gap-gutter-md">
              <p className="font-label text-label-sm text-outline">
                Paris-World is an interactive fiction powered by AI.
              </p>
              <a
                href="#call"
                className="inline-flex items-center justify-center gap-gutter-sm px-gutter-lg py-3 rounded bg-primary text-on-primary font-label text-label-lg transition-colors duration-state-change hover:bg-primary-container focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary"
              >
                <span className="material-symbols-outlined text-[18px]" aria-hidden="true">
                  call
                </span>
                <span>Speak with Marie</span>
              </a>
            </div>
          </div>
        </div>

        {/* Mobile & Tablet Scene Filmstrip */}
        <div
          className="xl:hidden flex gap-gutter-md overflow-x-auto pb-2 snap-x"
          aria-label="Scenes from Marie's Paris"
        >
          {SCENE_STILLS.map((still) => (
            <figure
              key={still.src}
              className="snap-start shrink-0 w-44 bg-surface-container/90 border border-outline-variant p-1.5 rounded-md"
            >
              <img
                src={still.src}
                alt={still.alt}
                className="w-full h-36 object-cover rounded-sm"
              />
              <figcaption className="pt-1.5 px-1 font-label text-label-sm text-on-surface-variant">
                {still.mobileCaption}
              </figcaption>
            </figure>
          ))}
        </div>
      </div>
    </section>
  );
}
