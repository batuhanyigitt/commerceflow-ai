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
  if (access.status !== 200) return { error: "Operator sign-in required." };
  if (!/^[1-9]\d{0,18}$/.test(id) || BigInt(id) > BigInt("9223372036854775807")) {
    return { error: "Invalid review ID." };
  }

  const decision = formData.get("decision");
  const input = formData.get("reason");
  const reason = typeof input === "string" ? input.trim() : "";
  if (decision !== "approve" && decision !== "reject") return { error: "Select a decision." };
  if (reason.length < 5 || reason.length > 1000) {
    return { error: "Enter a reason between 5 and 1,000 characters." };
  }

  let response: Response;
  try {
    response = await apiRequest(`/api/reviews/${id}/decision`, {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-Reviewer": access.username },
      body: JSON.stringify({ decision, reason }),
    });
  } catch {
    return { error: "Could not confirm your decision was saved. Refresh the page before trying again." };
  }

  if (response.status === 409) {
    return { error: "This review is no longer pending. Refresh the page for the latest status." };
  }
  if (response.status === 422) return { error: "Invalid decision or reason." };
  if (!response.ok) return { error: "Could not confirm your decision was saved. Refresh the page before trying again." };

  revalidatePath("/");
  revalidatePath("/audit");
  revalidatePath(`/reviews/${id}`);
  redirect(`/reviews/${id}`);
}
