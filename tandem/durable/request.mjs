// Pi fills in a ceiling from the model metadata. Leave the actual response
// budget to the provider, independently of the requested reasoning effort.
export function deepSeekRequest(payload, thinkingLevel) {
  const { max_tokens, max_completion_tokens, ...body } = payload;
  return { ...body, reasoning_effort: thinkingLevel };
}
