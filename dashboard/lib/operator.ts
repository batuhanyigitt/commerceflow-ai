import "server-only";
import { createHash, timingSafeEqual } from "node:crypto";

type OperatorAccess =
  | { status: 200; username: string }
  | { status: 401 | 503 };

function digest(value: string) {
  return createHash("sha256").update(value).digest();
}

export function operatorAccess(authorization: string | null): OperatorAccess {
  const username = process.env.DASHBOARD_OPERATOR_USER;
  const password = process.env.DASHBOARD_OPERATOR_PASSWORD;

  if (!username || !password) return { status: 503 };

  const credentials = Buffer.from(`${username}:${password}`, "utf8").toString("base64");
  if (!timingSafeEqual(digest(authorization ?? ""), digest(`Basic ${credentials}`))) {
    return { status: 401 };
  }
  return { status: 200, username };
}
