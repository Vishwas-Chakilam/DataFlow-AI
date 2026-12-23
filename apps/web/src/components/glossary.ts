/** Plain words for the technical terms that details sections keep. Add a term here, then write <Term name="…">. */
export const GLOSSARY = {
  typical: { term: 'Typical value', plain: 'The middle value when all are put in order: half are lower and half are higher. A few extreme values do not move it.', technical: 'Median' },
  average: { term: 'Average', plain: 'All values added up and divided by how many there are. A few extreme values can move it a lot.', technical: 'Arithmetic mean' },
  'usual range': { term: 'Usual range', plain: 'The range that holds the middle half of the values.', technical: 'Between the first and third quartiles' },
  unusual: { term: 'Unusual value', plain: 'A value far outside the usual range. It may be real or a mistake.', technical: 'More than three interquartile ranges beyond the quartiles' },
  linked: { term: 'Linked', plain: 'When one number is higher, the other tends to be higher too, or lower. It does not say that one causes the other.', technical: 'Spearman rank correlation' },
  hidden: { term: 'Hidden', plain: 'Groups with very few records are not shown on their own, so that nobody can be recognised.', technical: 'Small-group suppression' },
  repeats: { term: 'Repeats merged', plain: 'Rows that report the same thing twice, with the same ID and the same facts, are counted once.', technical: 'Deduplication by event ID' },
  'held back': { term: 'Held back', plain: 'Rows with the same ID that disagree with each other. They are kept aside, not deleted.', technical: 'Quarantine of conflicting duplicates' },
  totals: { term: 'Totals to check', plain: 'Sums of whole columns, to compare with the system the file came from.', technical: 'Control totals' },
  gap: { term: 'Gap', plain: 'A value that is empty or cannot be read.', technical: 'Missing (null) or invalid value' },
} as const

export type TermName = keyof typeof GLOSSARY
