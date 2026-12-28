export interface Player {
  id: string
  name: string
  username: string | null
  color: string | null
  isYou: boolean
  isRandom: boolean
  favorite: boolean
  mergedIntoId: string | null
}

export interface Commander {
  id: string
  name: string
  colors: string[] | null
  imageUri: string | null
  edhrecRank: number | null
  cmc: number | null
  deckName: string | null
  decklistUrl: string | null
  edhrecUrl: string
}

export interface OwnedDeckCard {
  cardName: string
  setCode: string | null
  collectorNumber: string | null
  quantity: number
  isFoil: boolean
  isCommander: boolean
  inclusionRate: number | null
  scryfallId: string | null
}

export interface OwnedDeck {
  id: string
  ownerId: string
  ownerName: string
  commanderId: string
  commanderName: string
  name: string | null
  source: string
  moxfieldDeckId: string | null
  moxfieldUrl: string | null
  edhrecUrl: string
  cardCount: number
}

export interface OwnedDeckDetail extends OwnedDeck {
  cards: OwnedDeckCard[]
}

export interface BinderCard {
  cardName: string
  setCode: string | null
  collectorNumber: string | null
  quantity: number
  isFoil: boolean
  scryfallId: string | null
}

export type RecommendationAction = 'add' | 'remove'
export type RecommendationStatus = 'proposed' | 'approved' | 'ignored'
export type ArchetypeRole = 'ramp' | 'draw' | 'removal' | 'land'

export type RecommendationSourceType = 'binder' | 'deck'

export interface Recommendation {
  id: string
  deckId: string
  action: RecommendationAction
  cardName: string
  /** Null for a cut EDHREC doesn't list for this commander at all. */
  inclusionRate: number | null
  /** EDHREC synergy, in percentage points like inclusionRate. */
  synergy: number | null
  /** inclusionRate + weighted synergy: what ranking and thresholds use. */
  score: number | null
  role: ArchetypeRole | null
  sourceType: RecommendationSourceType | null
  sourceDeckId: string | null
  sourceDeckName: string | null
  /** The other half of a one-for-one swap (add ↔ cut), if paired. */
  pairId: string | null
  status: RecommendationStatus
  appliedAt: string | null
  createdAt: string
}

export interface ArchetypeRoleStat {
  count: number
  target: number
  met: boolean
}

export type ArchetypeStats = Record<ArchetypeRole, ArchetypeRoleStat>

export interface CardSyncStatus {
  cardCount: number
  syncedAt: string | null
}

export interface CardSummary {
  name: string
  manaCost: string | null
  typeLine: string | null
  colorIdentity: string[] | null
}

export interface EdhrecSyncStatus {
  commanderCount: number
  staleCount: number
  oldestSyncedAt: string | null
  newestSyncedAt: string | null
  failedCommanderNames: string[]
}

export interface BinderCardFit {
  cardName: string
  deckId: string
  deckName: string
  commanderName: string
  inclusionRate: number
  synergy: number | null
  score: number
  edhrecUrl: string
}

export interface CardFitResult {
  deckId: string
  deckName: string
  commanderName: string
  inclusionRate: number
  synergy: number | null
  score: number
  edhrecUrl: string
}

export interface DeckStat {
  commanderId: string
  commanderName: string
  edhrecRank: number | null
  gamesPlayed: number
  wins: number
  winRate: number
  lastPlayed: string | null
  firstPlayed: string | null
  daysSinceLastPlayed: number | null
  retired: boolean
}

export interface SpeedDeckStat extends DeckStat {
  avg: number
  min: number
  max: number
  unit: 'minutes' | 'turns'
}

export interface Streak {
  length: number
  startDate: string | null
  endDate: string | null
}

export interface PlayerStreaks {
  longestWinStreak: Streak
  longestLossStreak: Streak
}

export interface PlayerSummary {
  decks: DeckStat[]
  leastPlayed: DeckStat[]
  longestSincePlayed: DeckStat[]
  fastestToWin: SpeedDeckStat[]
  slowestToWin: SpeedDeckStat[]
  streaks: PlayerStreaks
}

export interface YearlyPlayerByUniqueDecks {
  playerId: string
  name: string
  uniqueDecks: number
  games: number
}

export interface YearlyPlayerByWinRate {
  playerId: string
  name: string
  games: number
  wins: number
  rate: number
}

export interface YearlyPlayerByWins {
  playerId: string
  name: string
  wins: number
  games: number
}

export interface YearlyPlayerByGames {
  playerId: string
  name: string
  games: number
  uniqueDecks: number
}

export interface YearlyPlayerStreak {
  playerId: string
  name: string
  length: number
  startDate: string | null
  endDate: string | null
}

export interface YearlyCommanderByMostPlayed {
  commanderId: string
  name: string
  games: number
  players: number
  wins: number
}

export interface YearlyCommanderByMostWins {
  commanderId: string
  name: string
  wins: number
  games: number
  rate: number
}

export interface YearlyCommanderSpeed {
  commanderId: string
  name: string
  wins: number
  avg: number
  min: number
  max: number
}

export interface YearlySummary {
  year: number
  totalGames: number
  avgMinutesPerGame: number | null
  avgTurnsPerGame: number | null
  uniquePlayers: number
  uniqueCommanders: number
  playersByUniqueDecks: YearlyPlayerByUniqueDecks[]
  playersByWinRate: YearlyPlayerByWinRate[]
  playersByWins: YearlyPlayerByWins[]
  playersByGames: YearlyPlayerByGames[]
  playersByWinStreak: YearlyPlayerStreak[]
  playersByLossStreak: YearlyPlayerStreak[]
  commandersByMostPlayed: YearlyCommanderByMostPlayed[]
  commandersByMostWins: YearlyCommanderByMostWins[]
  commandersFastestToWin: YearlyCommanderSpeed[]
  commandersSlowestToWin: YearlyCommanderSpeed[]
}
