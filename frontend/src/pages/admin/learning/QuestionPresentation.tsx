import type { ReactNode } from 'react';
import { Tag } from 'antd';
import { QUESTION_TYPES, type QuestionContent } from '@/api/learning';
import MarkdownRenderer from '@/shared/components/MarkdownRenderer';

export function QuestionAnswers({ question }: { question: Pick<QuestionContent, 'correct_answer' | 'explanation' | 'source_excerpt'> }) {
  return <div className="learning-answer-result">
    <p>正确答案：{question.correct_answer.join('、')}</p>
    <h4>答案解析</h4><MarkdownRenderer content={question.explanation} />
    <blockquote><strong>文章依据</strong><MarkdownRenderer content={question.source_excerpt} /></blockquote>
  </div>;
}

export default function QuestionPresentation({ question, index, name, answers = [], onAnswer, children }: {
  question: Pick<QuestionContent, 'question_type' | 'stem' | 'options'>; index: number; name: string;
  answers?: string[]; onAnswer?: (answers: string[]) => void; children?: ReactNode;
}) {
  return <fieldset className="learning-preview-question">
    <legend><Tag color="processing">{QUESTION_TYPES[question.question_type]}</Tag>{index + 1}. <span role="heading" aria-level={3}>{question.stem}</span></legend>
    {question.options.map((option) => <label className={`learning-answer-option${onAnswer ? '' : ' is-readonly'}`} key={option.key}>
      <input type={question.question_type === 'multiple_choice' ? 'checkbox' : 'radio'} name={name}
        checked={answers.includes(option.key)} disabled={!onAnswer} onChange={(event) => onAnswer?.(
          question.question_type === 'multiple_choice'
            ? event.target.checked ? [...answers, option.key] : answers.filter((answer) => answer !== option.key)
            : [option.key])} />
      <span>{option.key}. {option.text}</span>
    </label>)}
    {children}
  </fieldset>;
}
