using System;
using System.Collections.Generic;
using System.Security.Cryptography;
using System.Text;
using Newtonsoft.Json.Linq;

namespace SocRlBridge.Game
{
    internal sealed class HashedOwnerResultCacheMetrics
    {
        internal int Count { get; set; }
        internal int Capacity { get; set; }
        internal int HighWaterCount { get; set; }
        internal long Insertions { get; set; }
        internal long Evictions { get; set; }
        internal long AlreadyAbsentHits { get; set; }
        internal long AuthorityMismatchRejections { get; set; }
    }

    /// <summary>
    /// Bounded terminal-result cache for caller-owned cleanup leases.
    ///
    /// The 256-bit cleanup capability is never retained.  Entries store only a
    /// domain-separated SHA-256 ownership digest plus a closed, caller-safe result.
    /// This supports lost-ACK cleanup without turning a lease identifier into
    /// authority or retaining reusable secret material.
    /// </summary>
    internal sealed class BoundedHashedOwnerResultCache : IDisposable
    {
        private sealed class Entry
        {
            internal string Owner;
            internal string Kind;
            internal byte[] CapabilityDigest;
            internal JObject Result;
            internal LinkedListNode<string> RecencyNode;
        }

        private readonly int _capacity;
        private readonly Dictionary<string, Entry> _entries;
        private readonly LinkedList<string> _recency = new LinkedList<string>();
        private int _highWaterCount;
        private long _insertions;
        private long _evictions;
        private long _alreadyAbsentHits;
        private long _authorityMismatchRejections;
        private bool _disposed;

        internal BoundedHashedOwnerResultCache(int capacity)
        {
            if (capacity <= 0)
                throw new ArgumentOutOfRangeException(
                    nameof(capacity), "capacity must be positive");
            _capacity = capacity;
            _entries = new Dictionary<string, Entry>(StringComparer.Ordinal);
        }

        internal void Touch(
            string identifier,
            string owner,
            string kind,
            byte[] capability,
            JObject result)
        {
            ThrowIfDisposed();
            ValidateArguments(identifier, owner, kind, capability, result);
            var digest = ComputeOwnershipDigest(owner, kind, capability);
            try
            {
                if (_entries.TryGetValue(identifier, out var existing))
                {
                    if (!AuthorityMatches(existing, owner, kind, digest))
                    {
                        _authorityMismatchRejections++;
                        throw new InvalidOperationException(
                            "A terminal lease identifier cannot be rebound to another authority.");
                    }
                    existing.Result = (JObject)result.DeepClone();
                    _recency.Remove(existing.RecencyNode);
                    _recency.AddLast(existing.RecencyNode);
                    return;
                }

                var node = _recency.AddLast(identifier);
                _entries.Add(identifier, new Entry
                {
                    Owner = owner,
                    Kind = kind,
                    CapabilityDigest = (byte[])digest.Clone(),
                    Result = (JObject)result.DeepClone(),
                    RecencyNode = node
                });
                _insertions++;
                _highWaterCount = Math.Max(_highWaterCount, _entries.Count);

                if (_entries.Count <= _capacity) return;
                var oldest = _recency.First
                    ?? throw new InvalidOperationException(
                        "Terminal lease recency index is inconsistent.");
                _recency.RemoveFirst();
                if (!_entries.TryGetValue(oldest.Value, out var evicted) ||
                    !_entries.Remove(oldest.Value))
                {
                    throw new InvalidOperationException(
                        "Terminal lease lookup index is inconsistent.");
                }
                BoundedSecretOwnerTombstoneCache.Wipe(evicted.CapabilityDigest);
                evicted.Result = null;
                _evictions++;
            }
            finally
            {
                BoundedSecretOwnerTombstoneCache.Wipe(digest);
            }
        }

        internal bool TryGet(
            string identifier,
            string owner,
            string kind,
            byte[] capability,
            out JObject result,
            out bool authorityMismatch)
        {
            ThrowIfDisposed();
            ValidateArguments(identifier, owner, kind, capability, new JObject());
            result = null;
            authorityMismatch = false;
            if (!_entries.TryGetValue(identifier, out var entry)) return false;
            var digest = ComputeOwnershipDigest(owner, kind, capability);
            try
            {
                if (!AuthorityMatches(entry, owner, kind, digest))
                {
                    authorityMismatch = true;
                    _authorityMismatchRejections++;
                    return false;
                }
                _alreadyAbsentHits++;
                _recency.Remove(entry.RecencyNode);
                _recency.AddLast(entry.RecencyNode);
                result = (JObject)entry.Result.DeepClone();
                return true;
            }
            finally
            {
                BoundedSecretOwnerTombstoneCache.Wipe(digest);
            }
        }

        internal HashedOwnerResultCacheMetrics Metrics()
        {
            ThrowIfDisposed();
            return new HashedOwnerResultCacheMetrics
            {
                Count = _entries.Count,
                Capacity = _capacity,
                HighWaterCount = _highWaterCount,
                Insertions = _insertions,
                Evictions = _evictions,
                AlreadyAbsentHits = _alreadyAbsentHits,
                AuthorityMismatchRejections = _authorityMismatchRejections
            };
        }

        internal static byte[] ComputeOwnershipDigest(
            string owner,
            string kind,
            byte[] capability)
        {
            if (string.IsNullOrWhiteSpace(owner) || string.IsNullOrWhiteSpace(kind) ||
                capability == null || capability.Length != 32)
                throw new ArgumentException(
                    "Terminal lease ownership requires an owner, kind and 256-bit capability.");
            var prefix = Encoding.UTF8.GetBytes(
                "socrl-hashed-owner-result/1\n" +
                owner.Length + ":" + owner + "\n" +
                kind.Length + ":" + kind + "\n");
            var framed = new byte[prefix.Length + capability.Length];
            try
            {
                Buffer.BlockCopy(prefix, 0, framed, 0, prefix.Length);
                Buffer.BlockCopy(
                    capability, 0, framed, prefix.Length, capability.Length);
                using (var sha = SHA256.Create())
                    return sha.ComputeHash(framed);
            }
            finally
            {
                BoundedSecretOwnerTombstoneCache.Wipe(prefix);
                BoundedSecretOwnerTombstoneCache.Wipe(framed);
            }
        }

        public void Dispose()
        {
            if (_disposed) return;
            foreach (var entry in _entries.Values)
            {
                BoundedSecretOwnerTombstoneCache.Wipe(entry.CapabilityDigest);
                entry.Result = null;
            }
            _entries.Clear();
            _recency.Clear();
            _disposed = true;
        }

        private static bool AuthorityMatches(
            Entry entry,
            string owner,
            string kind,
            byte[] digest)
        {
            return string.Equals(entry.Owner, owner, StringComparison.Ordinal) &&
                   string.Equals(entry.Kind, kind, StringComparison.Ordinal) &&
                   BoundedSecretOwnerTombstoneCache.FixedTimeEquals(
                       entry.CapabilityDigest, digest);
        }

        private static void ValidateArguments(
            string identifier,
            string owner,
            string kind,
            byte[] capability,
            JObject result)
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
            if (result == null)
                throw new ArgumentNullException(nameof(result));
        }

        private void ThrowIfDisposed()
        {
            if (_disposed) throw new ObjectDisposedException(GetType().FullName);
        }
    }
}
