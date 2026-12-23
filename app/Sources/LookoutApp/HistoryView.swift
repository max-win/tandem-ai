import AppKit
import LookoutClient
import LookoutCore
import SwiftUI

/// History: every question and answer, newest first, grouped by day. 640 x 520.
struct HistoryView: View {
    @ObservedObject var state: AppState
    @State var query = ""
    @State var copied: UUID?
    @State var opened: Set<UUID> = []  // exchanges whose follow-ups are all shown

    var filtered: [Exchange] {
        guard !query.isEmpty else { return state.exchanges }
        return state.exchanges.filter { $0.matches(query) }
    }

    var groups: [(String, [Exchange])] {
        let cal = Calendar.current
        var order: [String] = []
        var byDay: [String: [Exchange]] = [:]
        for e in filtered {
            let k = cal.isDateInToday(e.asked) ? "Today" : cal.isDateInYesterday(e.asked) ? "Yesterday"
                : e.asked.formatted(.dateTime.weekday(.wide).month().day())
            if byDay[k] == nil { order.append(k) }
            byDay[k, default: []].append(e)
        }
        return order.map { ($0, byDay[$0]!) }
    }

    var body: some View {
        VStack(spacing: 0) {
            HStack(spacing: 10) {
                Image(systemName: "magnifyingglass").foregroundStyle(P.ink3)
                TextField("Search questions and answers", text: $query).textFieldStyle(.plain).font(T.body)
                Spacer()
                if !state.exchanges.isEmpty {
                    Button("Clear all") { state.clearConversations() }.buttonStyle(LinkButton(color: P.cutaway))
                }
            }
            .padding(.horizontal, 16).frame(height: 46)
            Divider().overlay(P.hairline)
            if filtered.isEmpty {
                VStack(spacing: 10) {
                    LookoutMark(size: 40)
                    Text(query.isEmpty ? "No questions yet" : "Nothing matches").font(T.headline).foregroundStyle(P.ink)
                    Text(query.isEmpty ? "Turn on the mic in the menu bar, say \u{201C}Computer\u{201D}, and ask about your screen." : "Try other words.")
                        .font(T.callout).foregroundStyle(P.ink2)
                }
                .frame(maxWidth: .infinity, maxHeight: .infinity)
            } else {
                ScrollView {
                    LazyVStack(alignment: .leading, spacing: 18) {
                        ForEach(groups, id: \.0) { g in
                            VStack(alignment: .leading, spacing: 8) {
                                SectionHeader(text: g.0)
                                ForEach(g.1) { card($0) }
                            }
                        }
                    }
                    .padding(16)
                }
            }
        }
        .background(P.surface)
        .tint(P.canopy)
        .frame(width: 720, height: 600)
    }

    func card(_ e: Exchange) -> some View {
        VStack(alignment: .leading, spacing: 6) {
            HStack(alignment: .firstTextBaseline, spacing: 6) {
                Image(systemName: e.spoken ? "mic.fill" : "keyboard").font(.system(size: 10)).foregroundStyle(P.canopy)
                Text(e.title).font(T.headline).foregroundStyle(P.ink)
                    .textSelection(.enabled)
                Spacer()
                Text(e.asked.formatted(date: .omitted, time: .shortened)).font(T.caption).foregroundStyle(P.ink3)
            }
            if !e.answer.isEmpty {
                Text(e.answer).font(T.body).foregroundStyle(P.ink2).textSelection(.enabled)
                    .fixedSize(horizontal: false, vertical: true)
                if let later = e.followUps, !later.isEmpty { followUps(e.id, later) }
                HStack {
                    Spacer()
                    Button(copied == e.id ? "Copied" : "Copy answer") {
                        NSPasteboard.general.clearContents()
                        NSPasteboard.general.setString(e.said, forType: .string)
                        copied = e.id
                    }
                    .buttonStyle(LinkButton())
                }
            } else {
                Text("No answer recorded.").font(T.callout).foregroundStyle(P.ink3)
            }
        }
        .padding(12)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(RoundedRectangle(cornerRadius: Theme.Radius.card).fill(P.surfaceSunken))
    }

    /// What Tandem said later about the same request: the last one, and the rest on demand.
    func followUps(_ id: UUID, _ all: [String]) -> some View {
        let open = opened.contains(id) || !query.isEmpty
        return VStack(alignment: .leading, spacing: 6) {
            if all.count > 1, query.isEmpty {
                Button(open ? "Show less" : "\(all.count - 1) earlier update\(all.count == 2 ? "" : "s")") {
                    if open { opened.remove(id) } else { opened.insert(id) }
                }
                .buttonStyle(LinkButton())
            }
            ForEach(Array((open ? all : Array(all.suffix(1))).enumerated()), id: \.offset) { _, t in
                Text(t).font(T.callout).foregroundStyle(P.ink2).textSelection(.enabled).fixedSize(horizontal: false, vertical: true)
            }
        }
        .padding(.leading, 10)
        .overlay(alignment: .leading) { Rectangle().fill(P.hairlineStrong).frame(width: 1.5) }
    }
}
