import { describe, expect, it } from "vitest";
import { isUuid, sessionToThreadId } from "./threadId";

describe("sessionToThreadId", () => {
  it("maps a legacy session id to a stable UUID", async () => {
    const a = await sessionToThreadId("session_1797479384379_oxe3il2cg");
    const b = await sessionToThreadId("session_1797479384379_oxe3il2cg");
    expect(isUuid(a)).toBe(true);
    expect(a).toBe(b);
    expect(a[14]).toBe("4");
    expect("89ab").toContain(a[19]);
  });

  it("gives different sessions different threads", async () => {
    expect(await sessionToThreadId("session_1")).not.toBe(await sessionToThreadId("session_2"));
  });

  it("keeps UUID session ids as they are", async () => {
    const id = "760ECD7A-37E8-4895-8210-A7B891ABE195";
    expect(await sessionToThreadId(id)).toBe(id.toLowerCase());
  });
});
