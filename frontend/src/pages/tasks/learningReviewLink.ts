export function learningReviewLink(taskId: string, kind: unknown): string | null {
  return kind === 'learning_question_review' || kind === 'learning_article_review'
    ? `/tasks/reviews/${encodeURIComponent(taskId)}` : null;
}
