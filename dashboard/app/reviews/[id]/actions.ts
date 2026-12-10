"use server";

import { revalidatePath } from "next/cache";
import { headers } from "next/headers";
import { redirect } from "next/navigation";
import { apiRequest } from "@/lib/api";
import { operatorAccess } from "@/lib/operator";

type DecisionState = { error: string | null };

export async function saveReviewDecision(
  id: string, _previous: DecisionState, formData: FormData,
): Promise<DecisionState> {
  const access = operatorAccess((await headers()).get("authorization"));
  if (access.status !== 200) return { error: "Operatör girişi gerekiyor." };
  if (!/^[1-9]\d{0,18}$/.test(id) || BigInt(id) > BigInt("9223372036854775807")) {
    return { error: "İnceleme kimliği geçersiz." };
  }

  const decision = formData.get("decision");
  const input = formData.get("reason");
  const reason = typeof input === "string" ? input.trim() : "";
  if (decision !== "approve" && decision !== "reject") return { error: "Bir karar seç." };
  if (reason.length < 5 || reason.length > 1000) {
    return { error: "Gerekçe 5 ile 1000 karakter arasında olmalı." };
  }

  let response: Response;
  try {
    response = await apiRequest(`/api/reviews/${id}/decision`, {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-Reviewer": access.username },
      body: JSON.stringify({ decision, reason }),
    });
  } catch {
    return { error: "Kararın kaydedildiği doğrulanamadı. Tekrar göndermeden önce sayfayı yenile." };
  }

  if (response.status === 409) {
    return { error: "İnceleme artık beklemede değil. Son durumu görmek için sayfayı yenile." };
  }
  if (response.status === 422) return { error: "Karar veya gerekçe geçersiz." };
  if (!response.ok) return { error: "Karar doğrulanamadı. Tekrar göndermeden önce sayfayı yenile." };

  revalidatePath("/");
  revalidatePath("/audit");
  revalidatePath(`/reviews/${id}`);
  redirect(`/reviews/${id}`);
}
