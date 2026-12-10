import { useEffect, useState } from "react";
import { CloudRain, Clock, MapPin, RefreshCw } from "lucide-react";
import type { ParisStatusResponse } from "../lib/api";

interface ParisWindowProps {
  status: ParisStatusResponse | null;
  loading: boolean;
  error: string | null;
  onRetry: () => void;
}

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

export function ParisWindow({ status, loading, error, onRetry }: ParisWindowProps) {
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
        id="window"
        aria-label="Paris Window"
        className="rounded-2xl border border-cream-paris/15 bg-indigo-cobalt/80 p-6 sm:p-10 shadow-2xl"
      >
        <p className="text-sm uppercase tracking-widest text-amber-tungsten/90">Paris Window</p>
        <h1 className="mt-2 font-serif text-3xl sm:text-4xl font-semibold text-cream-paris">
          Looking toward Père Lachaise…
        </h1>
        <p className="mt-4 text-cream-paris/70">Checking the Paris clock and weather.</p>
      </section>
    );
  }

  if (error && !status) {
    return (
      <section
        id="window"
        aria-label="Paris Window"
        className="rounded-2xl border border-red-400/30 bg-indigo-cobalt/90 p-6 sm:p-10 shadow-2xl"
      >
        <p className="text-sm uppercase tracking-widest text-amber-tungsten">Paris Window</p>
        <h1 className="mt-2 font-serif text-3xl sm:text-4xl font-semibold text-cream-paris">
          Paris-World Voice Exchange
        </h1>
        <p className="mt-3 text-red-200" role="alert">
          {error}
        </p>
        <button
          type="button"
          onClick={onRetry}
          className="mt-5 inline-flex items-center gap-2 rounded-lg bg-amber-tungsten px-4 py-2.5 text-sm font-semibold text-indigo-paris hover:brightness-105"
        >
          <RefreshCw className="h-4 w-4" aria-hidden="true" />
          Try again
        </button>
      </section>
    );
  }

  if (!status) return null;

  const isRaining =
    typeof status.weather === "string" &&
    /(rain|drizzle|shower)/i.test(status.weather);
  const skyClass = `sky-${status.time_of_day}`;
  const liveClock = formatTickingClock(status.local_time, elapsedSeconds);

  return (
    <section
      id="window"
      aria-label="Paris Window"
      data-time-of-day={status.time_of_day}
      className={`relative overflow-hidden rounded-2xl border border-cream-paris/15 ${skyClass} ${
        isRaining ? "is-raining" : ""
      } p-6 sm:p-10 shadow-2xl`}
    >
      <div className="relative z-10 flex flex-col gap-6">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div className="inline-flex items-center gap-2 rounded-full border border-cream-paris/20 bg-indigo-paris/60 px-3.5 py-1.5 text-xs font-medium text-cream-paris backdrop-blur-sm">
            <span aria-hidden="true">{status.presence_emoji}</span>
            <span>{status.presence_label}</span>
          </div>

          <div className="flex flex-wrap items-center gap-4 text-sm text-cream-paris/90">
            <span className="inline-flex items-center gap-1.5">
              <Clock className="h-4 w-4 text-amber-tungsten" aria-hidden="true" />
              <span>
                {status.weekday}, <time dateTime={status.date}>{status.date}</time> ·{" "}
                <span className="font-mono tabular-nums">{liveClock}</span> Paris
              </span>
            </span>

            {status.weather && (
              <span className="inline-flex items-center gap-1.5">
                {isRaining ? (
                  <CloudRain className="h-4 w-4 text-amber-tungsten" aria-hidden="true" />
                ) : (
                  <MapPin className="h-4 w-4 text-amber-tungsten" aria-hidden="true" />
                )}
                <span>
                  {status.temperature !== null
                    ? `${Math.round(status.temperature)}°C, ${status.weather}`
                    : status.weather}
                </span>
              </span>
            )}
          </div>
        </div>

        <div>
          <p className="text-xs font-semibold uppercase tracking-[0.2em] text-amber-tungsten">
            Paris · 20e Arrondissement
          </p>
          <h1 className="mt-2 font-serif text-3xl sm:text-5xl font-semibold tracking-tight text-cream-paris">
            Call Marie Moreau in Paris
          </h1>
        </div>

        <blockquote className="rounded-xl border-l-2 border-amber-tungsten bg-indigo-paris/55 p-4 sm:p-5 backdrop-blur-sm">
          <p className="font-serif text-lg sm:text-xl italic leading-relaxed text-cream-paris">
            “{status.micro_event}”
          </p>
          {status.book_progress && (
            <footer className="mt-2 text-xs text-cream-paris/70">
              Currently reading: {status.book_progress}
            </footer>
          )}
        </blockquote>

        <div className="space-y-1.5 text-sm text-cream-paris/90">
          <p>
            Marie is a fictional Parisian living in a persistent world. Call her, get to know her,
            practise French, and come back to see what&apos;s changed.
          </p>
          <p className="text-xs text-cream-paris/75">
            Paris-World is an interactive fiction powered by AI.
          </p>
        </div>
      </div>
    </section>
  );
}
