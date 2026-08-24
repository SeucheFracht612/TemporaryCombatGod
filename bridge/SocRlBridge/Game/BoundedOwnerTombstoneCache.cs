using System;
using System.Collections.Generic;

namespace SocRlBridge.Game
{
    /// <summary>
    /// Resource domains are part of handle authority.  A released handle can only
    /// acknowledge an ambiguous cleanup retry for the same owner and endpoint kind.
    /// </summary>
    internal enum ResourceHandleDomain
    {
        Simulation,
        EngineState,
        LegacySnapshot,
        InternalCheckpoint
    }

    internal sealed class OwnerTombstoneMetrics
    {
        public int Count { get; set; }
        public int Capacity { get; set; }
        public long Insertions { get; set; }
        public long Evictions { get; set; }
        public long AlreadyAbsentHits { get; set; }
        public long AuthorityMismatchRejects { get; set; }
    }

    /// <summary>
    /// Strictly bounded recent-history cache for SDK CSPRNG handles.
    ///
    /// Active registries remain authoritative and must always be checked before this
    /// cache.  Eviction therefore never releases a resource.  It only forgets old
    /// successful-release/lost-ack history whose UUID4 identifier the SDK will not
    /// intentionally reuse.
    /// </summary>
    internal sealed class BoundedOwnerTombstoneCache
    {
        private sealed class Entry
        {
            public string Owner;
            public ResourceHandleDomain Domain;
            public LinkedListNode<string> RecencyNode;
        }

        private readonly int _capacity;
        private readonly Dictionary<string, Entry> _entries;
        private readonly LinkedList<string> _recency = new LinkedList<string>();
        private long _insertions;
        private long _evictions;
        private long _alreadyAbsentHits;
        private long _authorityMismatchRejects;

        internal BoundedOwnerTombstoneCache(int capacity)
        {
            if (capacity <= 0)
                throw new ArgumentOutOfRangeException(nameof(capacity), "capacity must be positive");
            _capacity = capacity;
            _entries = new Dictionary<string, Entry>(StringComparer.Ordinal);
        }

        internal int Count => _entries.Count;

        internal bool ContainsIdentifier(string identifier)
        {
            if (identifier == null) throw new ArgumentNullException(nameof(identifier));
            return _entries.ContainsKey(identifier);
        }

        internal void Touch(
            string identifier,
            string owner,
            ResourceHandleDomain domain)
        {
            if (string.IsNullOrWhiteSpace(identifier))
                throw new ArgumentException("identifier must be non-empty", nameof(identifier));
            if (string.IsNullOrWhiteSpace(owner))
                throw new ArgumentException("owner must be non-empty", nameof(owner));
            if (domain == ResourceHandleDomain.InternalCheckpoint)
                throw new ArgumentException(
                    "Internal checkpoints must never enter a public handle tombstone cache.",
                    nameof(domain));

            if (_entries.TryGetValue(identifier, out var existing))
            {
                if (!string.Equals(existing.Owner, owner, StringComparison.Ordinal) ||
                    existing.Domain != domain)
                {
                    _authorityMismatchRejects++;
                    throw new InvalidOperationException(
                        "A recent resource identifier cannot be rebound to another authority domain.");
                }
                _recency.Remove(existing.RecencyNode);
                _recency.AddLast(existing.RecencyNode);
                return;
            }

            var node = _recency.AddLast(identifier);
            _entries.Add(identifier, new Entry
            {
                Owner = owner,
                Domain = domain,
                RecencyNode = node
            });
            _insertions++;

            if (_entries.Count <= _capacity) return;
            var oldest = _recency.First
                ?? throw new InvalidOperationException("Tombstone recency index is inconsistent.");
            _recency.RemoveFirst();
            if (!_entries.Remove(oldest.Value))
                throw new InvalidOperationException("Tombstone lookup index is inconsistent.");
            _evictions++;
        }

        internal bool TryAcknowledgeAbsent(
            string identifier,
            string owner,
            ResourceHandleDomain domain)
        {
            if (identifier == null) throw new ArgumentNullException(nameof(identifier));
            if (!_entries.TryGetValue(identifier, out var entry)) return false;
            if (!string.Equals(entry.Owner, owner, StringComparison.Ordinal) ||
                entry.Domain != domain)
            {
                _authorityMismatchRejects++;
                return false;
            }
            _alreadyAbsentHits++;
            _recency.Remove(entry.RecencyNode);
            _recency.AddLast(entry.RecencyNode);
            return true;
        }

        internal OwnerTombstoneMetrics Metrics()
        {
            return new OwnerTombstoneMetrics
            {
                Count = _entries.Count,
                Capacity = _capacity,
                Insertions = _insertions,
                Evictions = _evictions,
                AlreadyAbsentHits = _alreadyAbsentHits,
                AuthorityMismatchRejects = _authorityMismatchRejects
            };
        }
    }
}
