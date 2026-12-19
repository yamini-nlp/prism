import { useMutation } from "@tanstack/react-query";
import { verifyClaims, type VerificationResponse } from "@/lib/api";

export function useVerification() {
  return useMutation<VerificationResponse, Error, { answer: string; contextChunks: string[] }>({
    mutationFn: ({ answer, contextChunks }) => verifyClaims(answer, contextChunks),
  });
}
