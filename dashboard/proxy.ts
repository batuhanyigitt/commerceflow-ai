import { NextResponse, type NextRequest } from "next/server";
import { operatorAccess } from "./lib/operator";

export function proxy(request: NextRequest) {
  const access = operatorAccess(request.headers.get("authorization"));

  if (access.status === 503) {
    return new NextResponse("Operatör erişimi yapılandırılmamış.", {
      status: 503,
      headers: { "Cache-Control": "no-store" },
    });
  }
  if (access.status === 401) {
    return new NextResponse("Operatör girişi gerekiyor.", {
      status: 401,
      headers: {
        "Cache-Control": "no-store",
        "WWW-Authenticate": 'Basic realm="CommerceFlow", charset="UTF-8"',
      },
    });
  }

  const response = NextResponse.next();
  response.headers.set("Cache-Control", "private, no-store");
  return response;
}

export const config = {
  // Every route except Next.js build assets: a new page is protected without anyone remembering to add it here.
  matcher: ["/((?!_next/static|_next/image|favicon.ico).*)"],
};
