/** EDHREC synergy for a card with its commander: how much more (or less)
 * often this commander's decks run it than other decks of the same colours.
 * Hidden when EDHREC has no synergy for the card. */
export function SynergyTag({ synergy }: { synergy: number | null }) {
  if (synergy == null) return null
  const rounded = Math.round(synergy)
  return (
    <span
      className={`tabular-nums shrink-0 text-xs ${rounded > 0 ? 'text-series-1' : 'text-muted'}`}
      title="EDHREC synergy: how much more often this commander's decks run the card than other decks in its colours"
    >
      {rounded > 0 ? '+' : ''}
      {rounded}% syn
    </span>
  )
}
