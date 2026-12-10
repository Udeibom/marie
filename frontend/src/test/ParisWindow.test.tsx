import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { ParisWindow } from "../components/ParisWindow";
import type { ParisStatusResponse, TimeOfDay } from "../lib/api";

function makeStatus(overrides: Partial<ParisStatusResponse> = {}): ParisStatusResponse {
  return {
    date: "2026-12-10",
    weekday: "Thursday",
    local_time: "18:30",
    weather: "clear sky",
    temperature: 9.0,
    time_of_day: "blue_hour",
    presence_label: "Walking home through the 11e",
    presence_emoji: "🌆",
    micro_event: "Benoît asked for custom brass framing today.",
    book_progress: "page 112 of La Vie devant soi",
    ...overrides,
  };
}

describe("ParisWindow", () => {
  it.each<TimeOfDay>(["morning", "afternoon", "blue_hour", "night"])(
    "renders %s sky class and live world info",
    (tod) => {
      render(
        <ParisWindow
          status={makeStatus({ time_of_day: tod })}
          loading={false}
          error={null}
          onRetry={vi.fn()}
        />
      );
      const section = screen.getByLabelText("Paris Window");
      expect(section).toHaveClass(`sky-${tod}`);
      expect(section).toHaveAttribute("data-time-of-day", tod);
      expect(screen.getByText(/Paris-World is an interactive fiction powered by AI/i)).toBeInTheDocument();
    }
  );

  it("applies is-raining class when weather mentions rain or drizzle", () => {
    const { rerender } = render(
      <ParisWindow
        status={makeStatus({ weather: "light drizzle" })}
        loading={false}
        error={null}
        onRetry={vi.fn()}
      />
    );
    expect(screen.getByLabelText("Paris Window")).toHaveClass("is-raining");

    rerender(
      <ParisWindow
        status={makeStatus({ weather: "clear sky" })}
        loading={false}
        error={null}
        onRetry={vi.fn()}
      />
    );
    expect(screen.getByLabelText("Paris Window")).not.toHaveClass("is-raining");
  });

  it("renders loading and error retry states", async () => {
    const onRetry = vi.fn();
    const { rerender } = render(
      <ParisWindow status={null} loading={true} error={null} onRetry={onRetry} />
    );
    expect(screen.getByText(/Looking toward Père Lachaise/i)).toBeInTheDocument();

    rerender(
      <ParisWindow
        status={null}
        loading={false}
        error="Unable to reach the Paris-World server."
        onRetry={onRetry}
      />
    );
    expect(screen.getByRole("alert")).toHaveTextContent("Unable to reach");
    await userEvent.click(screen.getByRole("button", { name: /try again/i }));
    expect(onRetry).toHaveBeenCalledTimes(1);
  });
});
