export type ProblemFacets = { difficulties: string[]; tags: string[] };

/** The seeded templates use these levels; user libraries may add their own. */
export const defaultDifficulties = ["入门", "简单", "中等", "困难"];

export function difficultyOptions(facets: ProblemFacets | null): string[] {
  const values = [...defaultDifficulties, ...(facets?.difficulties ?? [])];
  return Array.from(new Set(values.map(value => value.trim()).filter(Boolean)));
}

export function tagSuggestions(facets: ProblemFacets | null): string[] {
  return Array.from(new Set((facets?.tags ?? []).map(value => value.trim()).filter(Boolean)));
}
