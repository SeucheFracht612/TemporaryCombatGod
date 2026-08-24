using System;
using System.Collections.Generic;

namespace SocRlBridge.Game
{
    internal sealed class SecretOwnerTombstoneMetrics
    {
        public int Count { get; set; }
        public int Capacity { get; set; }
        public long Insertions { get; set; }
        public long Evictions { get; set; }
        public long AlreadyAbsentHits { get; set; }
        public long AuthorityMismatchRejects { get; set; }
    }

    /// <summary>
    /// Bounded recent-history cache for private capability-owned resources.
    ///
    /// Identifiers are only addresses.  An absent-resource acknowledgement is
    /// returned solely when the simulation/session owner, resource kind, and the
    /// full 256-bit creation capability all match.  Secret comparison is fixed
    /// work for equal-width tokens, and every retained copy is wiped on eviction
    /// or disposal.
    /// </summary>
    internal sealed class BoundedSecretOwnerTombstoneCache : IDisposable
    {
        private sealed class Entry
        {
            public string Owner;
            public string Kind;
            public byte[] Capability;
            public LinkedListNode<string> RecencyNode;
        }

        private readonly int _capacity;
        private readonly Dictionary<string, Entry> _entries;
        private readonly LinkedList<string> _recency = new LinkedList<string>();
        private long _insertions;
        private long _evictions;
        private long _alreadyAbsentHits;
        private long _authorityMismatchRejects;
        private bool _disposed;

        internal BoundedSecretOwnerTombstoneCache(int capacity)
        {
            if (capacity <= 0)
                throw new ArgumentOutOfRangeException(
                    nameof(capacity), "capacity must be positive");
            _capacity = capacity;
            _entries = new Dictionary<string, Entry>(StringComparer.Ordinal);
        }

        internal int Count => _entries.Count;

        internal bool ContainsIdentifier(string identifier)
        {
            ThrowIfDisposed();
            if (identifier == null) throw new ArgumentNullException(nameof(identifier));
            return _entries.ContainsKey(identifier);
        }

        internal void Touch(
            string identifier,
            string owner,
            string kind,
            byte[] capability)
        {
            ThrowIfDisposed();
            ValidateArguments(identifier, owner, kind, capability);
            if (_entries.TryGetValue(identifier, out var existing))
            {
                if (!AuthorityMatches(existing, owner, kind, capability))
                {
                    _authorityMismatchRejects++;
                    throw new InvalidOperationException(
                        "A recent secret-owned identifier cannot be rebound to another authority.");
                }
                _recency.Remove(existing.RecencyNode);
                _recency.AddLast(existing.RecencyNode);
                return;
            }

            var node = _recency.AddLast(identifier);
            _entries.Add(identifier, new Entry
            {
                Owner = owner,
                Kind = kind,
                Capability = CloneCapability(capability),
                RecencyNode = node
            });
            _insertions++;

            if (_entries.Count <= _capacity) return;
            var oldest = _recency.First
                ?? throw new InvalidOperationException(
                    "Secret tombstone recency index is inconsistent.");
            _recency.RemoveFirst();
            if (!_entries.TryGetValue(oldest.Value, out var evicted) ||
                !_entries.Remove(oldest.Value))
            {
                throw new InvalidOperationException(
                    "Secret tombstone lookup index is inconsistent.");
            }
            Wipe(evicted.Capability);
            _evictions++;
        }

        internal bool TryAcknowledgeAbsent(
            string identifier,
            string owner,
            string kind,
            byte[] capability,
            out bool authorityMismatch)
        {
            ThrowIfDisposed();
            ValidateArguments(identifier, owner, kind, capability);
            authorityMismatch = false;
            if (!_entries.TryGetValue(identifier, out var entry)) return false;
            if (!AuthorityMatches(entry, owner, kind, capability))
            {
                authorityMismatch = true;
                _authorityMismatchRejects++;
                return false;
            }
            _alreadyAbsentHits++;
            _recency.Remove(entry.RecencyNode);
            _recency.AddLast(entry.RecencyNode);
            return true;
        }

        internal SecretOwnerTombstoneMetrics Metrics()
        {
            ThrowIfDisposed();
            return new SecretOwnerTombstoneMetrics
            {
                Count = _entries.Count,
                Capacity = _capacity,
                Insertions = _insertions,
                Evictions = _evictions,
                AlreadyAbsentHits = _alreadyAbsentHits,
                AuthorityMismatchRejects = _authorityMismatchRejects
            };
        }

        internal void Clear()
        {
            ThrowIfDisposed();
            foreach (var entry in _entries.Values)
                Wipe(entry.Capability);
            _entries.Clear();
            _recency.Clear();
        }

        public void Dispose()
        {
            if (_disposed) return;
            foreach (var entry in _entries.Values)
                Wipe(entry.Capability);
            _entries.Clear();
            _recency.Clear();
            _disposed = true;
        }

        internal static bool FixedTimeEquals(byte[] left, byte[] right)
        {
            if (left == null || right == null) return false;
            var difference = left.Length ^ right.Length;
            var maximum = Math.Max(left.Length, right.Length);
            for (var index = 0; index < maximum; index++)
            {
                var leftValue = index < left.Length ? left[index] : (byte)0;
                var rightValue = index < right.Length ? right[index] : (byte)0;
                difference |= leftValue ^ rightValue;
            }
            return difference == 0;
        }

        internal static void Wipe(byte[] value)
        {
            if (value == null) return;
            for (var index = 0; index < value.Length; index++)
                System.Threading.Volatile.Write(ref value[index], (byte)0);
        }

        private static bool AuthorityMatches(
            Entry entry,
            string owner,
            string kind,
            byte[] capability)
        {
            return string.Equals(entry.Owner, owner, StringComparison.Ordinal) &&
                   string.Equals(entry.Kind, kind, StringComparison.Ordinal) &&
                   FixedTimeEquals(entry.Capability, capability);
        }

        private static byte[] CloneCapability(byte[] capability)
        {
            var clone = new byte[capability.Length];
            Buffer.BlockCopy(capability, 0, clone, 0, capability.Length);
            return clone;
        }

        private static void ValidateArguments(
            string identifier,
            string owner,
            string kind,
            byte[] capability)
        {
            if (string.IsNullOrWhiteSpace(identifier))
                throw new ArgumentException(
                    "identifier must be non-empty", nameof(identifier));
            if (string.IsNullOrWhiteSpace(owner))
                throw new ArgumentException("owner must be non-empty", nameof(owner));
            if (string.IsNullOrWhiteSpace(kind))
                throw new ArgumentException("kind must be non-empty", nameof(kind));
            if (capability == null || capability.Length != 32)
                throw new ArgumentException(
                    "capability must contain exactly 256 bits", nameof(capability));
        }

        private void ThrowIfDisposed()
        {
            if (_disposed) throw new ObjectDisposedException(GetType().FullName);
        }
    }
}
