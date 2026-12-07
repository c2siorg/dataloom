import { fireEvent, render, screen } from "@testing-library/react";
import { describe, it, expect, vi } from "vitest";
import { useState } from "react";
import PasswordVisibilityToggle from "../PasswordVisibilityToggle";

describe("PasswordVisibilityToggle", () => {
  it("renders the Show password button when the password is hidden", () => {
    render(<PasswordVisibilityToggle showPassword={false} onToggle={vi.fn()} />);

    const button = screen.getByRole("button", {
      name: "Show password",
    });

    expect(button).toBeTruthy();
    expect(button.getAttribute("aria-pressed")).toBe("false");
    expect(button.getAttribute("type")).toBe("button");
  });

  it("renders the Hide password button when the password is visible", () => {
    render(<PasswordVisibilityToggle showPassword={true} onToggle={vi.fn()} />);

    const button = screen.getByRole("button", {
      name: "Hide password",
    });

    expect(button).toBeTruthy();
    expect(button.getAttribute("aria-pressed")).toBe("true");
  });

  it("calls onToggle when the button is clicked", () => {
    const onToggle = vi.fn();

    render(<PasswordVisibilityToggle showPassword={false} onToggle={onToggle} />);

    fireEvent.click(screen.getByRole("button", { name: "Show password" }));

    expect(onToggle).toHaveBeenCalledTimes(1);
  });

  it("marks the decorative icon as hidden from screen readers", () => {
    render(<PasswordVisibilityToggle showPassword={false} onToggle={vi.fn()} />);

    const button = screen.getByRole("button", {
      name: "Show password",
    });

    const icon = button.querySelector("svg");

    expect(icon).not.toBeNull();
    expect(icon?.getAttribute("aria-hidden")).toBe("true");
  });

  it("toggles between Show password and Hide password when clicked", () => {
    function TestHarness() {
      const [showPassword, setShowPassword] = useState(false);

      return (
        <PasswordVisibilityToggle
          showPassword={showPassword}
          onToggle={() => setShowPassword((visible) => !visible)}
        />
      );
    }

    render(<TestHarness />);

    // Initially hidden.
    expect(screen.getByRole("button", { name: "Show password" })).toBeTruthy();

    // Show the password.
    fireEvent.click(screen.getByRole("button", { name: "Show password" }));

    const hideButton = screen.getByRole("button", {
      name: "Hide password",
    });

    expect(hideButton.getAttribute("aria-pressed")).toBe("true");

    // Hide the password again.
    fireEvent.click(hideButton);

    const showButton = screen.getByRole("button", {
      name: "Show password",
    });

    expect(showButton.getAttribute("aria-pressed")).toBe("false");
  });
});
