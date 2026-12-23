import { describe, it, expect } from "vitest";
import { NextRequest } from "next/server";
import { isSameOrigin } from "@/lib/origin";

function request(headers: Record<string, string>) {
  return new NextRequest("http://localhost:3000/api/auth/set-token", { method: "POST", headers });
}

describe("isSameOrigin", () => {
  it("accepts a matching origin", () => {
    expect(isSameOrigin(request({ origin: "http://localhost:3000", host: "localhost:3000" }))).toBe(true);
  });

  it("prefers the forwarded host behind a proxy", () => {
    expect(isSameOrigin(request({ origin: "https://prism.example", host: "internal:3000", "x-forwarded-host": "prism.example" }))).toBe(true);
  });

  it("rejects another origin, a null origin and a missing origin", () => {
    expect(isSameOrigin(request({ origin: "https://evil.example", host: "localhost:3000" }))).toBe(false);
    expect(isSameOrigin(request({ origin: "null", host: "localhost:3000" }))).toBe(false);
    expect(isSameOrigin(request({ host: "localhost:3000" }))).toBe(false);
  });
});
